# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui tests/zenity-autonomous-integration.py.

Exercise autonomous graphical evidence with independent positive and negative
witnesses. These headless controls qualify the verdict, not desktop gestures.
"""

import copy
import ctypes
import errno
import fcntl
import hashlib
from contextlib import ExitStack, contextmanager, nullcontext, redirect_stderr, redirect_stdout
from functools import partial
import importlib.util
import io
import json
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import traceback
import time
import re
from types import SimpleNamespace
import unittest
from unittest import mock


PROJECT = Path(__file__).resolve().parents[1]
DRIVER = PROJECT / 'tests/zenity-autonomous-qualification.py'


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def record_public_clock(stamps):
    """Observe the clock reads of the driver under test, in order."""
    clock = CHECK.time.monotonic_ns
    proxy = mock.Mock(wraps=CHECK.time)

    def read():
        stamp = clock()
        stamps.append(stamp)
        return stamp

    proxy.monotonic_ns.side_effect = read
    return mock.patch.object(CHECK, 'time', proxy)


def remove_recorded_clocks(records, key, stamps):
    """Remove only exact, typed readings from a decoded copy of the public evidence."""
    actual = [record.pop(key, None) for record in records]
    if len(actual) != len(stamps) or any(type(value) is not int or value != stamp
                                         for value, stamp in zip(actual, stamps)):
        raise AssertionError('Public diagnostic clock differs from its observed reading')


def unique_diagnostic_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise AssertionError('Repeated field in public diagnostic JSON')
    return fields


CHECK = load_module('autonomous_qualification', DRIVER)
ADAPTER = load_module('autonomous_events', PROJECT / 'tests/zenity-x11-events.py')


def event(kind, when, **fields):
    if kind in ('window-mapped', 'progress-rendered', 'folder-mapped'):
        fields = {'real_window': True, 'window': 101, 'screenshot': 'window-101-1.ppm',
                  'screenshot_sha256': 'a' * 64, 'width': 480, 'height': 200, **fields}
    return {'event': kind, 'monotonic_ns': when, **fields}


def evidence(scenario='success', label=None, race_side='after-publication'):
    """Independent expected desktop observations, without calling the driver."""
    label = label or scenario
    row = {
        'scenario': scenario, 'label': label, 'status': 0, 'events': [],
        'output_present': True, 'output_verified': True,
        'result_discovered': True, 'result_published': True, 'partial_retained': False,
        'diagnostics_clean': True, 'state_clean': True,
        'process_scope': 'native-application-cgroup', 'terminal_populated': False,
        'observer_error': False, 'final_live': {}, 'final_windows': [],
        'url_in_argv': [], 'stage': {'transfer_active': True, 'ffmpeg_active': False},
        'closure_ns': 5_000_000_000, 'exit_ns': 6_000_000_000,
    }
    row['events'] = [
        event('window-mapped', 1_000_000_000, dialog='progress',
              title=f'qualification:{label}:progress', window=101),
        event('progress-value', 2_000_000_000, value=10),
        event('progress-rendered', 2_500_000_000, value=10, dialog='progress',
              title=f'qualification:{label}:progress'),
        event('progress-value', 3_000_000_000, value=99),
        event('window-mapped', 4_000_000_000, dialog='question',
              classification='success', title=f'qualification:{label}:question', window=102,
              displayed_path_exact=True, displayed_path_sha256='b' * 64),
    ]
    if scenario in ('error', 'cancel-transfer', 'cancel-ffmpeg', 'signal-entry', 'signal-progress'):
        row.update(output_present=False, output_verified=False, result_published=False)
        row['events'].pop()
    if scenario == 'error':
        row['status'] = 3
        row['events'].append(event('http-error-response', 3_500_000_000, status=404))
        row['events'].append(event('window-mapped', 4_000_000_000, dialog='question',
                                   classification='error', title=f'qualification:{label}:question', window=102))
    elif scenario in ('cancel-transfer', 'cancel-ffmpeg'):
        row['status'] = 130
        row['stage']['ffmpeg_active'] = scenario == 'cancel-ffmpeg'
        row['events'].append(event('input-action', 5_000_000_000, action='cancel',
                                   real_window=True, window=101,
                                   title=f'qualification:{label}:progress'))
        row['events'].append(event('dialog-result', 5_200_000_000, dialog='progress', status=1,
                                   title=f'qualification:{label}:progress'))
    elif scenario in ('signal-entry', 'signal-progress'):
        row['status'] = 143
        if scenario == 'signal-entry':
            row['result_discovered'] = False
            row['stage']['transfer_active'] = False
            row['events'] = [event('window-mapped', 1_000_000_000, dialog='entry',
                                    title=f'qualification:{label}:entry', window=101)]
    elif scenario == 'new-download':
        row['events'].extend([
            event('dialog-result', 4_100_000_000, dialog='question', status=0,
                  selected_action='new-download', title=f'qualification:{label}:question'),
            event('window-mapped', 4_200_000_000, dialog='entry',
                  title=f'qualification:{label}:entry', window=103),
            event('dialog-result', 4_300_000_000, dialog='entry', status=1,
                  title=f'qualification:{label}:entry'),
        ])
    elif scenario == 'open-folder':
        row['events'].extend([
            event('dialog-result', 4_100_000_000, dialog='question', status=0,
                  selected_action='open-folder', title=f'qualification:{label}:question'),
            event('folder-mapped', 4_200_000_000, destination_exact=True, location_property_exact=True,
                  title=f'qualification:{label}:folder', window=103),
            event('folder-gui-exited', 6_100_000_000, title=f'qualification:{label}:folder', viewer_alive=True),
            event('folder-closed', 6_200_000_000, title=f'qualification:{label}:folder', viewer_status=0),
        ])
    elif scenario == 'cancel-success-race':
        row['race_side'] = race_side
        before = race_side == 'before-publication'
        for item in row['events']:
            if item['event'] == 'progress-value' and item['value'] == 99:
                item['value'] = 97 if before else 100
        if before:
            row.update(status=130, output_present=False, output_verified=False, result_published=False)
            row['stage']['ffmpeg_active'] = True
            row['events'] = [item for item in row['events'] if item.get('classification') != 'success']
        row['closure_ns'] = 3_500_000_000
        row['events'].append(event('dialog-result', 3_800_000_000, dialog='progress', status=1,
                                   title=f'qualification:{label}:progress'))
        row['events'].append(event('race-attempt', 3_500_000_000,
                                   mapped=True, action_after_complete=False,
                                   final_present=not before, final_verified=not before,
                                   ffmpeg_active=before, result_published=not before))
        row['events'].append(event('input-action', 3_600_000_000, action='cancel',
                                   real_window=True, window=101,
                                   title=f'qualification:{label}:progress'))
        row['events'].sort(key=lambda item: item['monotonic_ns'])
    return row


def complete_evidence():
    scenarios = ('success', 'error', 'cancel-transfer', 'cancel-ffmpeg',
                 'new-download', 'open-folder', 'signal-entry', 'signal-progress')
    rows = [evidence(scenario) for scenario in scenarios]
    for side in ('before-publication', 'after-publication'):
        rows.extend(evidence('cancel-success-race', f'race-{side}-{index:02d}', side) for index in range(5))
    return {'schema': 1, 'scenarios': rows}


NATIVE_ADMISSION_CASES = {
    'receive': ('valid', 'directory', 'non-socket', 'interrupted', 'received-signal',
                'synchronized', 'duplicate-channel', 'missing-channel'),
    'close': ('one', 'all', 'two-errors'),
}


class IsolatedCampaignTests(unittest.TestCase):
    def assert_native_admission_cases(self, group):
        # A failed ownership oracle may leave raw descriptors. The worker's exit reclaims only its own table.
        for case in NATIVE_ADMISSION_CASES[group]:
            with self.subTest(case=case):
                result = subprocess.run([sys.executable, '-IB', __file__, '--native-admission-case', group, case],
                                        capture_output=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, f'{group}/{case}\n'.encode('ascii'))

    def test_native_admission_releases_all_received_descriptors(self):
        self.assert_native_admission_cases('receive')

    def exercise_native_admission_receive(self, case):
        labels = ('first', 'middle', 'last')
        with tempfile.TemporaryDirectory() as temporary:
            with ExitStack() as fixture:
                root = Path(temporary)
                originals = []
                for label in labels:
                    (root / label).mkdir()
                    members = root / label / 'members'
                    members.touch()
                    is_directory = case == 'directory' and label == 'middle'
                    fd = os.open(members.parent if is_directory else members, os.O_RDONLY if is_directory else os.O_WRONLY)
                    fixture.callback(os.close, fd)
                    originals.append(fd)
                fixture.enter_context(mock.patch.object(CHECK, 'FIRST_QUALIFICATION_SIGNAL', None))
                previous = signal.signal(signal.SIGTERM, CHECK.qualification_interrupt)
                fixture.callback(signal.signal, signal.SIGTERM, previous)
                saved = os.dup(0)
                inherited = os.get_inheritable(0)
                fixture.callback(os.close, saved)
                fixture.callback(os.dup2, saved, 0, inheritable=inherited)
                channels = {} if case in ('synchronized', 'duplicate-channel', 'missing-channel') else None
                if case == 'non-socket':
                    empty = fixture.enter_context(open(os.devnull, 'rb', buffering=0))
                    os.dup2(empty.fileno(), 0)
                else:
                    tx, rx = socket.socketpair(type=socket.SOCK_SEQPACKET)
                    fixture.enter_context(tx)
                    fixture.enter_context(rx)
                    os.dup2(rx.fileno(), 0)
                    packet = ' '.join(labels).encode('ascii')
                    if channels is not None:
                        packet = b'S1 ' + packet
                        for _ in labels:
                            left, right = socket.socketpair(type=socket.SOCK_SEQPACKET)
                            fixture.enter_context(left)
                            fixture.enter_context(right)
                            originals.append(right.fileno())
                        if case == 'duplicate-channel':
                            originals[-1] = originals[-2]
                        if case == 'missing-channel':
                            originals.pop()
                    self.assertEqual(socket.send_fds(tx, [packet], originals), len(packet))
                received, duplicates = [], []
                recv, dup = socket.recv_fds, os.dup

                def observe_recv(*args):
                    result = recv(*args)
                    received.extend(result[1])
                    if case == 'received-signal':
                        os.kill(os.getpid(), signal.SIGTERM)
                        self.assertEqual(len(received), len(labels))
                    return result

                def observe_dup(fd):
                    duplicate = dup(fd)
                    if fd == 0:
                        duplicates.append(duplicate)
                    return duplicate

                registrations = []
                enter = ExitStack.enter_context
                resources = ExitStack()

                def register(stack, context):
                    if stack is resources:
                        registrations.append(type(context).__name__)
                        if case == 'interrupted' and len(registrations) == 2:
                            raise InterruptedError(errno.EINTR, 'fixture registration')
                    return enter(stack, context)

                library = mock.Mock()
                library.prctl.return_value = 0
                with (mock.patch.object(CHECK.ctypes, 'CDLL', return_value=library),
                      mock.patch.object(CHECK, 'Path', return_value=root),
                      mock.patch.object(CHECK.socket, 'recv_fds', side_effect=observe_recv),
                      mock.patch.object(CHECK.os, 'dup', side_effect=observe_dup),
                      mock.patch.object(ExitStack, 'enter_context', new=register), resources):
                    if case in ('valid', 'synchronized'):
                        admissions = CHECK.trial_admissions(labels, resources, channels=channels)
                        if channels is not None:
                            for label, fd in zip(labels, received[3:], strict=True):
                                with channels[label] as channel:
                                    self.assertEqual(channel.fileno(), fd)
                                    self.assertFalse(os.get_inheritable(fd))
                        for label, fd, original in zip(labels, received[:3], originals[:3], strict=True):
                            with admissions[label] as stream:
                                self.assertEqual(stream.fileno(), fd)
                                self.assertTrue(os.path.samestat(os.fstat(fd), os.fstat(original)))
                                self.assertFalse(os.get_inheritable(fd))
                            with self.assertRaises(OSError) as closed:
                                os.fstat(fd)
                            self.assertEqual(closed.exception.errno, errno.EBADF)
                    elif channels is not None:
                        reason = 'reused sampling channel' if case == 'duplicate-channel' else 'Incomplete native'
                        with self.assertRaisesRegex(ValueError, reason):
                            CHECK.trial_admissions(labels, resources, channels=channels)
                    else:
                        with self.assertRaises(OSError) as refused:
                            CHECK.trial_admissions(labels, resources)
                        expected = {'non-socket': errno.ENOTSOCK, 'directory': errno.EISDIR,
                                    'interrupted': errno.EINTR, 'received-signal': None}
                        self.assertEqual(refused.exception.errno, expected[case])
                        if case == 'received-signal':
                            self.assertIsInstance(refused.exception, InterruptedError)
                            self.assertIn(f'signal {int(signal.SIGTERM)}', str(refused.exception))
                        if case == 'interrupted':
                            self.assertEqual(len(registrations), 2)
                library.prctl.assert_called_once_with(4, 0, 0, 0, 0)
                self.assertEqual(len(received), 0 if case == 'non-socket' else len(originals))
                for fd in received + duplicates:
                    with self.assertRaises(OSError) as closed:
                        os.fstat(fd)
                    self.assertEqual(closed.exception.errno, errno.EBADF)
                if case == 'valid':
                    # This new owner even has the same open file description as the retired admission.
                    reused_fd = fcntl.fcntl(originals[0], fcntl.F_DUPFD_CLOEXEC, min(received))
                    self.assertIn(reused_fd, received)
                    expected_identity = os.fstat(originals[0])
            if case == 'valid':
                self.assertTrue(os.path.samestat(os.fstat(reused_fd), expected_identity))
                os.close(reused_fd)

    def test_native_admission_signals_and_multiple_close_faults(self):
        self.assert_native_admission_cases('close')

    def exercise_native_admission_close(self, case):
        with tempfile.TemporaryDirectory() as temporary:
            with ExitStack() as fixture:
                acquired = []
                real_close = os.close
                events = []
                first = PermissionError(errno.EACCES, 'first fixture close')

                for index in range(3):
                    path = Path(temporary) / str(index)
                    path.touch()
                    acquired.append(os.open(path, os.O_RDONLY))
                owned = acquired.copy()
                fixture.enter_context(mock.patch.object(CHECK, 'FIRST_QUALIFICATION_SIGNAL', None))
                previous = signal.signal(signal.SIGTERM, CHECK.qualification_interrupt)
                fixture.callback(signal.signal, signal.SIGTERM, previous)

                def close(fd):
                    index = acquired.index(fd)
                    events.append(index)
                    if len(events) == 1 and case != 'two-errors':
                        os.kill(os.getpid(), signal.SIGTERM)
                        events.append('signal returned')
                    real_close(fd)
                    if case == 'two-errors':
                        if index == 2:
                            raise first
                        if index == 0:
                            raise OSError(errno.ENOSPC, 'later fixture close')

                if case == 'one':
                    stream = fixture.enter_context(os.fdopen(acquired[0], 'rb', buffering=0, closefd=False))
                    with mock.patch.object(CHECK.os, 'close', side_effect=close), self.assertRaises(InterruptedError):
                        with CHECK.trial_admission(owned, stream):
                            self.assertEqual(stream.fileno(), acquired[0])
                    self.assertEqual(owned, acquired[1:])
                    self.assertEqual(events, [0, 'signal returned'])
                    CHECK.close_admissions(owned)
                else:
                    with mock.patch.object(CHECK.os, 'close', side_effect=close), self.assertRaises(OSError) as failure:
                        CHECK.close_admissions(owned)
                    if case == 'two-errors':
                        self.assertIs(failure.exception, first)
                        self.assertEqual(events, [2, 1, 0])
                        self.assertTrue(any(f'errno {errno.ENOSPC}' in note for note in first.__notes__))
                    else:
                        self.assertIsInstance(failure.exception, InterruptedError)
                        self.assertEqual(events, [2, 'signal returned', 1, 0])
                self.assertEqual(owned, [])
                for fd in acquired:
                    with self.assertRaises(OSError) as released:
                        os.fstat(fd)
                    self.assertEqual(released.exception.errno, errno.EBADF)
                if case == 'one':
                    reused_fd = os.open(Path(temporary) / '0', os.O_RDONLY)
                    self.assertIn(reused_fd, acquired)
                    expected_identity = os.fstat(reused_fd)
            if case == 'one':
                self.assertTrue(os.path.samestat(os.fstat(reused_fd), expected_identity))
                os.close(reused_fd)

    def test_admission_delivers_first_stop_request_after_the_scope_exits(self):
        with ExitStack() as fixture:
            fixture.enter_context(mock.patch.object(CHECK, 'FIRST_QUALIFICATION_SIGNAL', None))
            fixture.enter_context(mock.patch.object(CHECK, 'ADMISSION_EVENTS', {}))
            for number in (signal.SIGHUP, signal.SIGTERM):
                previous = signal.signal(number, CHECK.qualification_interrupt)
                fixture.callback(signal.signal, number, previous)
            received_in_scope = None
            with self.assertRaises(InterruptedError) as first:
                with CHECK.admission_update():
                    os.kill(os.getpid(), signal.SIGHUP)
                    received_in_scope = CHECK.FIRST_QUALIFICATION_SIGNAL
            self.assertEqual(received_in_scope, signal.SIGHUP, 'The stop request interrupted the admission update')
            self.assertEqual(re.findall(r'\bsignal ([0-9]+)\b', str(first.exception)), [str(int(signal.SIGHUP))])
            self.assertIsNone(CHECK.ADMISSION_INTERRUPTS)
            with self.assertRaises(InterruptedError) as second:
                os.kill(os.getpid(), signal.SIGTERM)
            self.assertEqual(str(second.exception), str(first.exception))
            self.assertTrue(any(re.search(rf'\bsignal {int(signal.SIGTERM)}\b', note)
                                for note in second.exception.__notes__))

    def test_admission_summary_reports_both_observations_in_their_witnessed_order(self):
        for case, expected_order in (('signal-first', 'signal-first'), ('operation-first', 'operation-first'),
                                     ('unknown', 'unknown'), ('unwinding', 'unknown'), ('same-call', 'unknown'),
                                     ('signal-only', None), ('error-only', None)):
            with self.subTest(case=case), ExitStack() as restores:
                restores.enter_context(mock.patch.object(CHECK, 'ADMISSION_EVENTS', {}))
                restores.enter_context(mock.patch.object(CHECK, 'FIRST_QUALIFICATION_SIGNAL', None))
                previous = signal.signal(signal.SIGHUP, CHECK.qualification_interrupt)
                restores.callback(signal.signal, signal.SIGHUP, previous)
                primary = OSError(errno.EIO, 'private-admission-secret')
                with self.assertRaises(OSError) as caught:
                    with CHECK.admission_phase('acquisition'), CHECK.admission_update():
                        if case in ('signal-first', 'signal-only', 'unknown'):
                            os.kill(os.getpid(), signal.SIGHUP)
                        if case == 'same-call':
                            with CHECK.admission_operation():
                                os.kill(os.getpid(), signal.SIGHUP)
                                raise primary
                        if case != 'signal-only':
                            if case == 'unwinding':
                                try:
                                    raise primary
                                except OSError:
                                    os.kill(os.getpid(), signal.SIGHUP)
                            if case != 'unknown':
                                CHECK.admission_operation_failed(primary, at_operation=True)
                            if case == 'operation-first':
                                os.kill(os.getpid(), signal.SIGHUP)
                            raise primary
                summary = CHECK.admission_summary({'passed': False, 'worker_code': 37})
                entry = summary['admission_observation']
                self.assertEqual({'passed': summary['passed'], 'worker_code': summary['worker_code']},
                                 {'passed': False, 'worker_code': 37})
                self.assertEqual(entry['observed_order'], expected_order)
                self.assertEqual(entry['first_signal'], None if case == 'error-only' else
                                 {'number': int(signal.SIGHUP), 'phase': 'acquisition'})
                self.assertEqual(entry['first_operation_failure'], None if case == 'signal-only' else
                                 {'category': 'OSError', 'errno': errno.EIO, 'phase': 'acquisition'})
                if case != 'signal-only':
                    self.assertIs(caught.exception, primary)
                self.assertNotIn('private-admission-secret', json.dumps(summary))

    def test_admission_close_preserves_the_observed_worker_outcome(self):
        labels = [label for _, label in CHECK.MATRIX]
        options = SimpleNamespace(watch_diagnostics=False, observer_diagnostics=False, observer_identity_diagnostics=False)
        for outcome in (0, 37, 'exception'):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as temporary:
                events = []
                root = Path(temporary)

                @contextmanager
                def admission():
                    events.append('enter')
                    try:
                        yield labels[0]
                    finally:
                        events.append('close')
                        raise OSError(errno.ENOSPC, 'fixture close')

                def worker(label, resource, path, argv, campaign, _acquire=None):
                    self.assertEqual((label, resource, path, argv), (labels[0], labels[0], root / labels[0], []))
                    self.assertRegex(campaign, r'^[0-9a-f]{32}$')
                    events.append('worker')
                    if outcome == 'exception':
                        raise PermissionError(errno.EACCES, 'fixture worker')
                    return outcome

                with (mock.patch.object(CHECK, 'trial_admissions', return_value={labels[0]: admission()}),
                      mock.patch.object(CHECK, 'source_identity', return_value={}),
                      mock.patch.object(CHECK, 'leaf_identity', return_value={'members': 8}),
                      mock.patch.object(CHECK, 'wait_empty_leaf', return_value={'terminal_populated': False}),
                      mock.patch.object(CHECK, 'isolated_trial', side_effect=worker),
                      mock.patch.object(CHECK, 'read_worker') as evidence,
                      mock.patch.object(CHECK, 'recover_worker_failure', return_value={'qualifying': False}) as recover,
                      redirect_stderr(io.StringIO())):
                    self.assertEqual(CHECK.isolated_campaign(options, ExitStack(), root), 1)
                summary = json.loads((root / 'summary.json').read_bytes())
                row = summary['trials'][0]
                self.assertEqual(events, ['enter', 'worker', 'close'])
                evidence.assert_not_called()
                recover.assert_called_once_with(root / labels[0] / 'export', summary['campaign'], labels[0], {'members': 8})
                self.assertEqual(row['recovery'], {'qualifying': False})
                self.assertIs(summary['passed'], False)
                self.assertEqual([trial['verdict'] for trial in summary['trials']], ['failed'] + ['unexecuted'] * 17)
                close_error = {'phase': 'admission-close', 'category': 'OSError'}
                if outcome == 'exception':
                    self.assertEqual(summary['failure'], {'phase': 'worker', 'category': 'PermissionError'})
                    self.assertNotIn('code', row)
                else:
                    self.assertIs(type(row.get('code')), int)
                    self.assertEqual(row.get('code'), outcome)
                    self.assertEqual(summary['failure'], close_error)
                self.assertEqual(summary['first_failed_trial'], {'label': labels[0], 'code': 37} if outcome == 37 else None)
                self.assertEqual(summary.get('cleanup_failure'), close_error)

    def test_isolated_worker_releases_preserve_its_status_and_ordered_failures(self):
        opts = SimpleNamespace(watch_diagnostics=False, observer_diagnostics=False, observer_identity_diagnostics=False)
        builder = load_module('trial_build', PROJECT / 'tests/observer_build.py')
        binary = builder.observer_binary()
        original = hashlib.sha256(binary.read_bytes()).digest()

        def truncate(source, target):
            target.write(source.read(1))

        with (tempfile.TemporaryDirectory() as temporary, ExitStack() as trial,
              (Path(temporary) / 'members').open('wb') as member,
              mock.patch.object(CHECK.shutil, 'copyfileobj', side_effect=truncate) as transfer,
              mock.patch.object(CHECK.subprocess, 'run') as launch):
            with self.assertRaisesRegex(ValueError, '^Incomplete private observer copy$'):
                CHECK.isolated_trial('success', member, Path(temporary) / 'output', [], 'a' * 32,
                                     lambda resource, phase: trial.enter_context(resource))
            transfer.assert_called_once()
            launch.assert_not_called()
            self.assertFalse(member.closed)

        cases = ((37, ('receiver',)), (0, ('staging',)), ('refused', ('staging',)),
                 ('refused', ('receiver', 'sender', 'staging', 'admission')),
                 (37, ('receiver', 'sender', 'staging', 'admission')))
        for result, faults in cases:
            with self.subTest(result=result, faults=faults), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                events = []
                copies = []
                real_temp, real_pair = tempfile.TemporaryDirectory, socket.socketpair

                class Resource:
                    def __init__(self, value, name):
                        self.value, self.name = value, name

                    def __enter__(self):
                        return self.value.__enter__()

                    def __getattr__(self, key):
                        return getattr(self.value, key)

                    def __exit__(self, *exc):
                        self.value.__exit__(*exc)
                        events.append(self.name)
                        if self.name in faults:
                            raise OSError(errno.ENOSPC, 'fixture cleanup')

                def staging(*, prefix, dir):
                    self.assertEqual((prefix, dir), ('zenity-worker-', '/tmp'))
                    return Resource(real_temp(prefix=prefix, dir=root), 'staging')

                def pair(*, type):
                    self.assertEqual(type, socket.SOCK_SEQPACKET)
                    tx, rx = real_pair(type=type)
                    return Resource(tx, 'sender'), Resource(rx, 'receiver')

                def worker(command, *, stdin, timeout):
                    self.assertEqual((command[0], timeout), ('/usr/bin/bwrap', 300))
                    mount = command.index('/tmp')
                    self.assertEqual(command[mount - 2], '--bind')
                    fixtures = Path(command[mount - 1])
                    staged = fixtures / binary.relative_to('/tmp')
                    if staged.is_file():
                        contents = set(fixtures.rglob('*'))
                        expected_paths = {staged, *staged.parents[:3]}
                        copies.append((staged.is_symlink(), staged.samefile(binary), staged.stat().st_mode & 0o7777,
                                       hashlib.sha256(staged.read_bytes()).digest(), contents == expected_paths))
                    data, received, flags, _ = socket.recv_fds(stdin, 1024, 1)
                    with ExitStack() as release:
                        for fd in received:
                            release.callback(os.close, fd)
                        self.assertEqual((data, flags, len(received)), (b'success', 0, 1))
                        self.assertTrue(os.path.samestat(os.fstat(received[0]), os.fstat(member.fileno())))
                    events.append('worker')
                    if result == 'refused':
                        raise PermissionError(errno.EACCES, 'fixture startup')
                    return SimpleNamespace(returncode=result)

                with ((root / 'members').open('wb') as member,
                      mock.patch.object(CHECK, 'trial_admissions', return_value={'success': Resource(nullcontext(member), 'admission')}),
                      mock.patch.object(CHECK, 'source_identity', return_value={}),
                      mock.patch.object(CHECK, 'leaf_identity', return_value={'members': 8}),
                      mock.patch.object(CHECK, 'wait_empty_leaf', return_value={'terminal_populated': False}),
                      mock.patch.object(CHECK.tempfile, 'TemporaryDirectory', side_effect=staging),
                      mock.patch.object(CHECK.socket, 'socketpair', side_effect=pair),
                      mock.patch.object(CHECK.subprocess, 'run', side_effect=worker),
                      mock.patch.object(CHECK, 'recover_worker_failure', return_value={'qualifying': False}) as recovery,
                      mock.patch.object(CHECK, 'read_worker') as evidence, redirect_stderr(io.StringIO())):
                    self.assertEqual(CHECK.isolated_campaign(opts, ExitStack(), root), 1)
                summary = json.loads((root / 'summary.json').read_bytes())
                trial = summary['trials'][0]
                self.assertEqual(copies, [(False, False, 0o700, original, True)], 'private observer copy')
                self.assertEqual(events, ['worker', 'receiver', 'sender', 'staging', 'admission'])
                self.assertFalse(any(root.glob('zenity-worker-*')))
                evidence.assert_not_called()
                recovery.assert_called_once_with(root / 'success' / 'export', summary['campaign'], 'success', {'members': 8})
                self.assertIs(summary['passed'], False)
                self.assertEqual([row['verdict'] for row in summary['trials']], ['failed'] + ['unexecuted'] * 17)
                expected = [{'phase': 'admission-close' if key == 'admission' else f'worker-{key}-close',
                             'category': 'OSError'} for key in faults]
                self.assertEqual(trial.get('code'), None if result == 'refused' else result)
                self.assertEqual(summary['first_failed_trial'], {'label': 'success', 'code': 37} if result == 37 else None)
                self.assertEqual(summary['failure'], {'phase': 'worker', 'category': 'PermissionError'} if result == 'refused' else expected[0])
                self.assertEqual(summary.get('cleanup_failure'), expected[0])
                self.assertEqual(summary.get('additional_cleanup_failures', []), expected[1:])

    def test_worker_progress_writer_rejects_unbounded_inputs_before_export(self):
        label, campaign = 'success', 'c' * 32
        private = 'private-fixture-marker'
        for fault in ('label', 'campaign', 'phase', 'measurement', 'terminal'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                if fault in ('label', 'campaign'):
                    with self.assertRaisesRegex(ValueError, 'Invalid worker diagnostic admission'):
                        CHECK.WorkerFailureTrace(root, private if fault == 'campaign' else campaign,
                                                 private if fault == 'label' else label)
                    self.assertEqual(list(root.iterdir()), [])
                    continue
                trace = CHECK.WorkerFailureTrace(root, campaign, label)
                trace.failure(True, ValueError(private))
                first = trace.path.read_bytes()
                if fault == 'phase':
                    trace.phase(private)
                elif fault == 'measurement':
                    trace.measurement(dict(phase='before-rescue', extra=private))
                else:
                    for sample in (private, {}, {'url_in_argv': None}):
                        trace.terminal(private, sample, None)
                data = trace.path.read_bytes()
                self.assertNotIn(private.encode(), data)
                if fault == 'terminal':
                    terminal = CHECK.read_worker_progress(root, campaign, label)['records'][2:]
                    self.assertEqual([(r['populated'], r['argv_exit_gaps'], r['exposure_count']) for r in terminal],
                                     [(None, None, None)] * 3)
                    trace.terminal(False, None, {(2, 7)})
                    trace.terminal(False, {'argv_exit_gaps': 3, 'url_in_argv': []}, ())
                    tail = CHECK.read_worker_progress(root, campaign, label)['records'][-2:]
                    self.assertEqual([(r['argv_exit_gaps'], r['exposure_count']) for r in tail], [(None, 1), (3, 0)])
                else:
                    self.assertTrue(trace.broken)
                    self.assertEqual(data, first)

    def test_worker_progress_releases_raw_descriptors_and_preserves_partial_prefix(self):
        label, campaign = 'success', 'a' * 32
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            opened, read_fds = set(), set()
            real_write, real_read = os.write, os.read
            def short_write(fd, data):
                opened.add(fd)
                return real_write(fd, data[:7])
            def short_read(fd, limit):
                read_fds.add(fd)
                return real_read(fd, min(7, limit))
            with mock.patch.object(CHECK.os, 'write', side_effect=short_write):
                trace = CHECK.WorkerFailureTrace(root, campaign, label)
                trace.failure(True, ValueError('private-value'))
            with mock.patch.object(CHECK.os, 'read', side_effect=short_read):
                initial = CHECK.read_worker_progress(root, campaign, label)
            self.assertEqual(initial['state'], 'available')
            self.assertEqual([r['event'] for r in initial['records']], ['admitted', 'first-failure'])
            self.assertTrue(opened and read_fds)
            for fd in opened | read_fds:
                with self.assertRaises(OSError) as unavailable:
                    os.fstat(fd)
                self.assertEqual(unavailable.exception.errno, errno.EBADF)
            writes = []
            def no_progress(fd, data):
                writes.append(fd)
                return real_write(fd, data[:5]) if len(writes) == 1 else 0
            with mock.patch.object(CHECK.os, 'write', side_effect=no_progress):
                trace.phase('finish-observer')
            self.assertTrue(trace.broken)
            self.assertEqual(len(writes), 2)
            with self.assertRaises(OSError) as unavailable:
                os.fstat(writes[0])
            self.assertEqual(unavailable.exception.errno, errno.EBADF)
            self.assertEqual(CHECK.read_worker_progress(root, campaign, label),
                             dict(qualifying=False, state='incomplete', records=initial['records']))

    def test_worker_progress_rejects_unbound_and_incomplete_records(self):
        label, campaign = 'cancel-ffmpeg', 'a' * 32
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            trace = CHECK.WorkerFailureTrace(root, campaign, label)
            with self.assertRaisesRegex(ValueError, 'diagnostic admission'):
                CHECK.WorkerFailureTrace(root, campaign, label)
            try:
                CHECK.require(False, 'private-test-marker')
            except ValueError as primary:
                site = primary.__traceback__.tb_next.tb_lineno
                trace.failure(True, primary)
            trace.failure(False, OSError(errno.EIO, 'later-private-error'))
            trace.phase('finish-observer')
            packet = dict(schema=1, qualifying=False, scope_label=label, phase='before-rescue',
                          monotonic_ns=5, child=dict(state='running', status=None), result='unknown')
            trace.measurement(packet)
            trace.phase('rescue-attempt')
            trace.measurement(dict(schema=1, qualifying=False, scope_label=label, phase='after-rescue',
                                   monotonic_ns=8, child=dict(state='exited', status=143)))
            accepted = CHECK.read_worker_progress(root, campaign, label)
            self.assertEqual(accepted['state'], 'available')
            self.assertIs(accepted['qualifying'], False)
            self.assertEqual([r['event'] for r in accepted['records']],
                             ['admitted', 'first-failure', 'cleanup', 'measurement', 'cleanup', 'measurement'])
            first = accepted['records'][1]
            self.assertEqual((first['origin'], first['category'], first['lines']), ('scenario', 'ValueError', [site]))
            self.assertEqual(accepted['records'][3]['packet'], packet)
            self.assertNotIn(b'private', trace.path.read_bytes())
            def assert_incomplete(requested_campaign, requested_label, expected_records):
                result = CHECK.read_worker_progress(root, requested_campaign, requested_label)
                expected = {'qualifying': False, 'state': 'incomplete', 'records': expected_records}
                self.assertTrue(result == expected and result['qualifying'] is False,
                                'An incomplete worker journal must retain only its validated prefix and remain nonqualifying')

            assert_incomplete(campaign, 'success', [])
            assert_incomplete('b' * 32, label, [])
            initial = trace.path.read_bytes()
            for tail in (b'{"event":', b'{"event":"cleanup","phase":"private-test-marker","at_ns":9223372036854775807}\n',
                         b'{"event":"cleanup","phase":"export","phase":"export","at_ns":9223372036854775807}\n'):
                with self.subTest(tail=tail):
                    trace.path.write_bytes(initial + tail)
                    assert_incomplete(campaign, label, accepted['records'])
            trace.path.write_bytes(initial)
            trace.path.chmod(0o644)
            assert_incomplete(campaign, label, [])
            trace.path.unlink()
            trace.path.symlink_to(root / 'unrelated')
            assert_incomplete(campaign, label, [])

    def test_worker_timeout_and_short_launch_retain_only_diagnostic_recovery(self):
        labels = [label for _, label in CHECK.MATRIX]
        options = SimpleNamespace(watch_diagnostics=False, observer_diagnostics=False, observer_identity_diagnostics=False)
        for stage in ('timeout', 'bwrap-unavailable', 'short-worker', 'changed-leaf'):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                leaves, output = root / 'leaves', root / 'campaign'
                leaves.mkdir()
                output.mkdir()
                for label in labels:
                    leaf = leaves / label
                    leaf.mkdir()
                    (leaf / 'members').write_bytes(b'')
                    (leaf / 'events').write_text('populated 0\n')
                admissions = {label: nullcontext() for label in labels}
                launches = []
                stamps = []
                def launch(label, _admission, directory, _options, campaign, _acquire=None):
                    launches.append((label, campaign))
                    if stage == 'bwrap-unavailable':
                        raise FileNotFoundError(errno.ENOENT, 'private-launch')
                    if stage == 'short-worker':
                        return 2
                    (directory / 'export').mkdir(mode=0o700, parents=True)
                    with record_public_clock(stamps):
                        trace = CHECK.WorkerFailureTrace(directory / 'export', campaign, label)
                        trace.failure(True, OSError(errno.ENOSPC, 'private-failure'))
                        trace.phase('finish-observer')
                    members = leaves / label / 'members'
                    if stage == 'changed-leaf':
                        members.rename(members.with_suffix('.previous'))
                    members.write_bytes(b'12345\n')
                    (leaves / label / 'events').write_text('populated 1\n')
                    raise subprocess.TimeoutExpired('private-timeout-command', 300)
                with (mock.patch.object(CHECK, 'trial_admissions', return_value=admissions),
                      mock.patch.object(CHECK, 'source_identity', return_value={}),
                      mock.patch.object(CHECK, 'Path', side_effect=lambda path: leaves if path == '/qualification/trials' else Path(path)),
                      mock.patch.object(CHECK, 'isolated_trial', side_effect=launch),
                      redirect_stderr(io.StringIO())):
                    self.assertEqual(CHECK.isolated_campaign(options, mock.Mock(), output), 1)
                summary = json.loads((output / 'summary.json').read_bytes(), object_pairs_hook=unique_diagnostic_fields)
                self.assertTrue(launches == [(labels[0], summary['campaign'])], 'Unexpected worker launch or campaign')
                self.assertEqual([s['verdict'] for s in summary['trials']], ['failed'] + ['unexecuted'] * 17)
                row = summary['trials'][0]
                recovered = row['recovery']
                self.assertIs(recovered['qualifying'], False)
                self.assertNotIn('private', json.dumps(summary))
                self.assertEqual(summary['failure']['phase'], 'worker-evidence' if stage == 'short-worker' else 'worker')
                if stage == 'short-worker':
                    self.assertEqual(row['code'], 2)
                    self.assertEqual(summary['first_failed_trial']['code'], 2)
                else:
                    self.assertNotIn('code', row)
                    self.assertIsNone(summary['first_failed_trial'])
                if stage in ('timeout', 'changed-leaf'):
                    self.assertEqual(summary['failure']['category'], 'TimeoutExpired')
                    progress = recovered['worker_progress']['records']
                    self.assertEqual((progress[1]['category'], progress[1]['errno']), ('OSError', errno.ENOSPC))
                    self.assertEqual(progress[-1]['phase'], 'finish-observer')
                    searchable = copy.deepcopy(summary)
                    campaign = searchable.pop('campaign')
                    self.assertTrue(type(campaign) is str and re.fullmatch('[0-9a-f]{32}', campaign) is not None,
                                    'Invalid public campaign identifier')
                    records = searchable['trials'][0]['recovery']['worker_progress']['records']
                    self.assertTrue(records[0].pop('campaign', None) == campaign, 'Worker progress belongs to another campaign')
                    remove_recorded_clocks(records, 'at_ns', stamps)
                    self.assertFalse('12345' in json.dumps(searchable), 'Private member reached the campaign summary')
                else:
                    self.assertEqual(recovered['worker_progress']['state'], 'absent')
                self.assertEqual(recovered['leaf_after_failure'], dict(state='unavailable') if stage == 'changed-leaf'
                                 else dict(state='observed', populated=stage == 'timeout', members_present=stage == 'timeout'))

    def test_sticky_verdict_and_stop_boundaries(self):
        labels = [label for _, label in CHECK.MATRIX]
        options = mock.Mock(watch_diagnostics=True, observer_diagnostics=True, observer_identity_diagnostics=True)
        for failure in ('scenario', 'confinement', 'interrupted', 'missing-terminal', 'close'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                launches, reads = [], []

                def launch(label, *_):
                    launches.append(label)
                    if failure == 'interrupted':
                        raise InterruptedError()
                    return 1

                def confinement(label):
                    if failure == 'confinement' and launches:
                        raise ValueError('not confined')
                    return {'terminal_populated': False, 'members_bytes': 0}

                def read(output, label, *_):
                    reads.append(label)
                    if failure in ('missing-terminal', 'close'):
                        raise FileNotFoundError()
                    return None

                admissions = {label: nullcontext() for label in labels}
                with (mock.patch.object(CHECK, 'trial_admissions', return_value=admissions),
                      mock.patch.object(CHECK, 'source_identity', return_value={}),
                      mock.patch.object(CHECK, 'leaf_identity', side_effect=lambda label: dict(members=labels.index(label))),
                      mock.patch.object(CHECK, 'wait_empty_leaf', side_effect=confinement),
                      mock.patch.object(CHECK, 'isolated_trial', side_effect=launch),
                      mock.patch.object(CHECK, 'read_worker', side_effect=read), redirect_stderr(io.StringIO())):
                    resources = mock.Mock()
                    if failure == 'close':
                        resources.close.side_effect = OSError()
                    self.assertEqual(CHECK.isolated_campaign(options, resources, root), 1)
                summary = json.loads((root / 'summary.json').read_bytes())
                manifest = json.loads((root / 'campaign-manifest.json').read_bytes())
                self.assertFalse(summary['passed'])
                self.assertEqual(summary['campaign'], manifest['campaign'])
                self.assertEqual([entry['label'] for entry in manifest['admissions']], labels)
                if failure == 'interrupted':
                    self.assertTrue(not reads, 'Interrupted launch reached worker evidence')
                    self.assertTrue(summary['failure'] == dict(phase='worker', category='InterruptedError'),
                                    'Interrupted launch lost its original failure')
                    self.assertTrue(summary['first_failed_trial'] is None, 'Interrupted launch reported a worker result')
                    self.assertFalse(any('code' in row for row in summary['trials']),
                                     'A trial reported a status before the first worker returned')
                else:
                    first = dict(label='success', code=1)
                    if failure == 'scenario':
                        first['report'] = 'success/export/summary.json'
                    self.assertEqual(summary['first_failed_trial'], first)
                if failure == 'close':
                    self.assertEqual(summary['failure']['phase'], 'worker-evidence')
                    self.assertEqual(summary['cleanup_failure']['phase'], 'admission-close')
                if failure == 'scenario':
                    self.assertEqual(launches, labels)
                    self.assertEqual(reads, labels)
                    self.assertEqual([row['verdict'] for row in summary['trials']], ['failed'] * 18)
                else:
                    self.assertEqual(launches, labels[:1])
                    self.assertEqual([row['verdict'] for row in summary['trials']], ['failed'] + ['unexecuted'] * 17)

    def test_worker_accepts_only_boolean_terminal_publication_and_discovery(self):
        leaf = dict(device=3, members=5, events=7)
        source = {'fixture.py': dict(mode=420, sha256='a' * 64)}
        campaign = 'b' * 32
        for scenario in ('success', 'signal-entry'):
            row = evidence(scenario)
            with tempfile.TemporaryDirectory() as temporary:
                output = Path(temporary)
                for item in row['events']:
                    if 'screenshot' in item:
                        pixels = b'P6\n1 1\n255\n' + bytes(3)
                        (output / item['screenshot']).write_bytes(pixels)
                        item['screenshot_sha256'] = hashlib.sha256(pixels).hexdigest()
                CHECK.write_json(output / 'summary.json', dict(scope='trial', schema=1, passed=True, errors=[],
                                                               failure=None, scenarios=[row]))
                CHECK.write_json(output / 'trial-identity.json', dict(label=scenario, campaign=campaign, leaf=leaf,
                                 pid_namespace=Path('/proc/self/ns/pid').stat().st_ino + 1))
                CHECK.write_json(output / 'source-identity.json', source)
                state = dict(scope_label=scenario, monotonic_ns=row['exit_ns'], live={}, zombies=[], url_in_argv=[],
                             terminal_populated=False, argv_exit_gaps=0, result_discovered=row['result_discovered'],
                             result_published=row['result_published'])
                path = output / (scenario + '.final-before-rescue.json')
                args = (output, scenario, scenario, campaign, source, leaf, 0)
                CHECK.write_json(path, state)
                self.assertEqual(CHECK.read_worker(*args), row)
                for field in ('result_published', 'result_discovered'):
                    for number in (int(state[field]), float(state[field])):
                        with self.subTest(scenario=scenario, field=field, wire_type=type(number).__name__):
                            CHECK.write_json(path, {**state, field: number})
                            with self.assertRaisesRegex(ValueError, '^Invalid exported terminal evidence$'):
                                CHECK.read_worker(*args)

    def test_failure_requires_authentic_output_and_pre_rescue_observation(self):
        label = 'error'
        campaign = 'a' * 32
        ns = Path('/proc/self/ns/pid').stat().st_ino
        source = {'sample': dict(mode=420, sha256='a' * 64)}
        leaf = dict(device=8, members=1, events=2)
        trial = dict(schema=1, scope='trial', passed=False, failure='Scenario qualification failed.',
                     errors=[dict(phase='Scenario qualification failed.', category='ValueError'),
                             dict(phase='Terminal process observation failed.', category='ValueError')], scenarios=[])
        witness = dict(label=label, campaign=campaign, leaf=leaf, pid_namespace=ns + 1)
        for fault in ('none', 'signal', 'export', 'wrong-identifier', 'wrong-leaf', 'same-namespace',
                      'wrong-source', 'wrong-label', 'missing-observation', 'wrong-status', 'truncated',
                      'false-positive', 'false-complete', 'missing-cgroup', 'storage', 'negative-namespace',
                      'boolean-schema', 'occupied-unreported', 'empty-reported', 'full-url-unreported',
                      'full-url-empty-reported', 'unknown-category', 'missing-post-fault',
                      'qualifying-post-fault', 'private-post-fault', 'inconsistent-child', 'reversed-rescue',
                      'rescue-complete', 'rescue-no-after', 'rescue-no-marker', 'rescue-no-files', 'after-only',
                      'marker-before-observation', 'marker-late', 'marker-wrong-label', 'marker-private'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                report, identity = copy.deepcopy(trial), copy.deepcopy(witness)
                if fault == 'boolean-schema':
                    report['schema'] = True
                if fault == 'negative-namespace':
                    identity['pid_namespace'] = -1
                if fault == 'unknown-category':
                    report['errors'][0]['category'] = 'MemoryError'
                if fault in ('empty-reported', 'full-url-empty-reported'):
                    report['errors'].append(dict(phase='Application cgroup occupied before rescue.'
                                                if fault == 'empty-reported' else 'Terminal URL argument exposure.'))
                if fault == 'storage':
                    report['errors'][0]['category'] = 'OSError'
                if fault == 'signal':
                    report['errors'][0]['category'] = 'InterruptedError'
                if fault == 'export':
                    report['errors'].append(dict(phase='Qualification evidence export failed.'))
                if fault == 'wrong-identifier':
                    identity['campaign'] = 'b' * 32
                if fault == 'wrong-leaf':
                    identity['leaf']['members'] += 1
                if fault == 'same-namespace':
                    identity['pid_namespace'] = ns
                if fault.startswith(('rescue-', 'marker-')):
                    report['errors'].append({'phase': 'Live process residue before rescue.'})
                CHECK.write_json(root / 'summary.json', report)
                CHECK.write_json(root / 'trial-identity.json', identity)
                CHECK.write_json(root / 'source-identity.json', {} if fault == 'wrong-source' else source)
                measurement = dict(schema=1, qualifying=fault == 'qualifying-post-fault', scope_label=label,
                                   phase='before-rescue', monotonic_ns=12, result='parent-not-acquired',
                                   child=dict(state='running', status=0 if fault == 'inconsistent-child' else None))
                if fault == 'private-post-fault':
                    measurement['argv'] = 'private-sentinel'
                if fault != 'missing-post-fault':
                    CHECK.write_json(root / (label + '.fault-before-rescue.json'), measurement)
                if fault in ('rescue-complete', 'reversed-rescue', 'rescue-no-after') or fault.startswith('marker-'):
                    marker = dict(event='failure-before-rescue', label='success' if fault == 'marker-wrong-label' else label,
                                  monotonic_ns={'marker-before-observation': 11, 'marker-late': 15}.get(fault, 13))
                    if fault == 'marker-private':
                        marker['argv'] = 'private-sentinel'
                    CHECK.write_json(root / (label + '.rescue.json'), marker)
                if fault in ('rescue-complete', 'reversed-rescue', 'rescue-no-marker', 'after-only') or fault.startswith('marker-'):
                    del measurement['result']
                    CHECK.write_json(root / (label + '.after-rescue.json'), dict(measurement, phase='after-rescue',
                                      monotonic_ns=11 if fault == 'reversed-rescue' else 14))
                if fault != 'missing-observation':
                    terminal = dict(scope_label='success' if fault == 'wrong-label' else label,
                                    observation_complete=False, terminal_populated=fault == 'occupied-unreported')
                    if fault.startswith('full-url-'):
                        terminal = dict(scope_label=label, terminal_populated=False, monotonic_ns=1,
                                        live={}, zombies=[], url_in_argv=[[3, 1]] if fault == 'full-url-unreported' else [])
                    if fault == 'truncated':
                        terminal = dict(scope_label=label)
                    if fault == 'false-positive':
                        terminal['url_in_argv'] = [[-1, 2]]
                    if fault == 'false-complete':
                        terminal['observation_complete'] = True
                    if fault == 'missing-cgroup':
                        del terminal['terminal_populated']
                    CHECK.write_json(root / (label + '.final-before-rescue.json'), terminal)
                code = 0 if fault == 'wrong-status' else 1
                args = (root, label, label, campaign, source, leaf, code)
                if fault in ('none', 'rescue-complete'):
                    self.assertIsNone(CHECK.read_worker(*args))
                else:
                    with self.assertRaises((ValueError, FileNotFoundError)):
                        CHECK.read_worker(*args)


class SynchronizedSampleTests(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        root = Path(private.name)
        self.folder = root / 'success'
        self.folder.mkdir()
        (self.folder / 'members').touch()
        self.events = self.folder / 'events'
        self.events.write_bytes(b'populated 1\nfrozen 0\n')
        self.enterContext(mock.patch.object(CHECK, 'Path', return_value=root))

    def test_only_a_bound_snapshot_survives_and_release_cannot_mask_a_read_fault(self):
        identity = CHECK.leaf_identity('success')
        prefix = f" success {identity['device']} {identity['members']} {identity['events']} ".encode()
        for case in ('valid', 'wrong-ack', 'not-frozen', 'stale', 'gap', 'gap-release', 'read-and-release', 'no-thaw'):
            with self.subTest(case=case), ExitStack() as stack:
                self.events.write_bytes(b'frozen 0\n')
                tx, rx = socket.socketpair(type=socket.SOCK_SEQPACKET)
                stack.enter_context(tx)
                stack.enter_context(rx)
                tx.settimeout(3)
                frames = []

                def serve():
                    for verb in (b'F', b'T'):
                        data = tx.recv(256)
                        frames.append(data)
                        frozen = case != 'not-frozen' if verb == b'F' else case == 'no-thaw'
                        self.events.write_bytes(b'frozen 1\n' if frozen else b'frozen 0\n')
                        wrong = case == 'wrong-ack' if verb == b'F' else case in ('gap-release', 'read-and-release')
                        tx.send(data + b'!' if wrong else data)

                called = []

                def observe():
                    called.append(self.events.read_bytes())
                    if case == 'read-and-release':
                        raise ProcessLookupError(errno.ESRCH, 'injected')
                    return dict(monotonic_ns=0 if case == 'stale' else time.monotonic_ns(),
                                argv_exit_gaps=int(case in ('gap', 'gap-release')))

                thread = threading.Thread(target=serve)
                thread.start()
                try:
                    if case == 'valid':
                        state = CHECK.synchronized_sample(rx, 'success', observe)
                        start, stop = state['sample_interval_ns']
                        self.assertLessEqual(start, state['monotonic_ns'])
                        self.assertLessEqual(state['monotonic_ns'], stop)
                    elif case == 'read-and-release':
                        with self.assertRaisesRegex(ProcessLookupError, 'injected') as failed:
                            CHECK.synchronized_sample(rx, 'success', observe)
                        self.assertEqual(failed.exception.errno, errno.ESRCH)
                        self.assertIsInstance(failed.exception.__cause__, ValueError)
                    else:
                        expected = {'wrong-ack': 'transaction', 'not-frozen': 'freeze state',
                                    'no-thaw': 'freeze state'}.get(case, 'Incomplete synchronized')
                        with self.assertRaisesRegex(ValueError, expected):
                            CHECK.synchronized_sample(rx, 'success', observe)
                finally:
                    thread.join(4)
                self.assertFalse(thread.is_alive())
                self.assertEqual(len(frames), 2)
                self.assertTrue(frames[0].startswith(b'F' + prefix))
                self.assertEqual(frames[1], b'T' + frames[0][1:])
                self.assertEqual(called, [] if case in ('wrong-ack', 'not-frozen') else [b'frozen 1\n'])

    def test_ledger_requires_every_interval_and_the_terminal_row(self):
        label = 'success'
        final = dict(live={}, zombies=[], url_in_argv=[], argv_exit_gaps=0, monotonic_ns=12,
                     sample_interval_ns=[11, 13], sample_number=2)
        first = dict(final, monotonic_ns=5, sample_interval_ns=[4, 6], sample_number=1)
        (self.folder / (label + '.final-before-rescue.json')).write_text(json.dumps(final))
        for rows, reason in (([first, final], None), ([], 'terminal'), ([first], 'terminal'),
                             ([final], 'Invalid synchronized'), ([first, first, final], 'Invalid synchronized'),
                             ([dict(first, argv_exit_gaps=1), final], 'Invalid synchronized'),
                             ([dict(first, sample_interval_ns=[4, 12]), final], 'Invalid synchronized'),
                             ([dict(first, sample_interval_ns=None), final], 'Invalid synchronized')):
            with self.subTest(reason=reason):
                (self.folder / (label + '.topology.jsonl')).write_text(''.join(json.dumps(r)+'\n' for r in rows))
                with self.assertRaisesRegex(ValueError, reason) if reason else nullcontext():
                    CHECK.check_sample_intervals(self.folder, label)

    def test_retirement_revokes_writes_and_requires_a_thawed_leaf(self):
        for frozen in (False, True):
            with self.subTest(frozen=frozen), ExitStack() as stack:
                server, client = socket.socketpair(type=socket.SOCK_SEQPACKET)
                stack.enter_context(server)
                stack.enter_context(client)
                server.settimeout(2)
                server.shutdown(socket.SHUT_WR)
                if frozen:
                    self.events.write_bytes(b'frozen 1\n')
                with self.assertRaisesRegex(ValueError, 'freeze state') if frozen else nullcontext():
                    CHECK.retire_sampler(client, 'success')
                self.assertEqual(server.recv(1), b'')
                with self.assertRaises(BrokenPipeError):
                    client.send(b'F')

    def test_external_action_uses_the_admitted_window_without_waiting_under_the_lock(self):
        watch = SimpleNamespace(label='success', channel=object(), lock=threading.Lock(), check=mock.Mock())
        display = mock.Mock()
        display.mapped_windows.return_value = [dict(title='progress', window=102)]
        with CHECK.driver_action(watch):
            self.assertTrue(watch.lock.locked())
            with self.assertRaisesRegex(AssertionError, 'progress window changed'):
                ADAPTER.Display.action(display, 'progress', 'cancel', self.folder / 'unexpected', expected_window=101)
        self.assertFalse(watch.lock.locked())
        display.wait_window.assert_not_called()
        self.assertFalse((self.folder / 'unexpected').exists())
        self.events.write_bytes(b'frozen 1\n')
        with self.assertRaisesRegex(ValueError, 'freeze state'), CHECK.driver_action(watch):
            self.fail('Gesture allowed during a freeze')
        self.assertFalse(watch.lock.locked())


class PlatformAdmissionTests(unittest.TestCase):
    def test_graphical_protocol_platforms(self):
        manual = PROJECT / 'tests/zenity-real-session-qualification.sh'
        binary = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='platform-probe-')))
        rpm = binary / 'rpm'
        rpm.write_text("""#!/bin/bash
[[ $# == 2 && $1 == --eval && $2 == '%{_arch}' ]] || exit 64
printf 'queried' >"$PROBE_RPM_RECEIPT" || exit 92
printf '%s\\n' "$PROBE_RPM_ARCH" || exit 93
exit "$PROBE_RPM_STATUS"
""", encoding='ascii')
        rpm.chmod(0o700)
        # Supply OS metadata only at the manual harness's trusted read. Stop at
        # its first fixture allocation so an admitted case cannot open a dialog.
        probe = r'''
release_id=$2
release_version=$3
probe_machine=$4
uname() { [[ $# == 1 && $1 == -m ]] && printf '%s\n' "${probe_machine}"; }
source() {
    [[ $1 == /etc/os-release ]] || return 1
    ID=$release_id
    VERSION_ID=$release_version
}
zenity() { return 1; }
mktemp() { return 75; }
builtin source "$1" success
'''
        cases = (
            ('fedora', '44', 'x86_64', 'x86_64', 0, False),
            ('fedora', '45', 'x86_64', 'x86_64', 0, True),
            ('ubuntu', '24.04', 'x86_64', 'x86_64', 0, False),
            ('fedora', '43', 'x86_64', 'x86_64', 0, False),
            ('fedora', '46', 'x86_64', 'x86_64', 0, False),
            ('ubuntu', '24.10', 'x86_64', 'x86_64', 0, False),
            ('debian', '45', 'x86_64', 'x86_64', 0, False),
            ('ubuntu', '45', 'x86_64', 'x86_64', 0, False),
            ('fedora', '', 'x86_64', 'x86_64', 0, False),
            ('fedora', '45', 'unsupported', 'x86_64', 0, False),
            ('fedora', '45', 'x86_64', 'unsupported', 0, False),
            ('fedora', '45', 'x86_64', 'x86_64', 37, False),
        )
        for index, (distro, version, machine, rpm_arch, rpm_status, admitted) in enumerate(cases):
            env = dict(PATH=str(binary) + os.pathsep + os.defpath, PROBE_RPM_ARCH=rpm_arch,
                       PROBE_RPM_STATUS=str(rpm_status))
            uses_rpm = (distro, version, machine) == ('fedora', '45', 'x86_64')
            with self.subTest(route='autonomous', distro=distro, version=version, machine=machine,
                              rpm_arch=rpm_arch, rpm_status=rpm_status):
                receipt = binary / f'autonomous-{index}'
                metadata = f'ID={distro}\nVERSION_ID="{version}"\n'
                # Stop at source identity, immediately after platform admission.
                with tempfile.TemporaryDirectory() as root, \
                        mock.patch.dict(os.environ, dict(env, PROBE_RPM_RECEIPT=str(receipt))), \
                        mock.patch.object(sys, 'argv', [str(DRIVER)]), \
                        mock.patch.object(CHECK.tempfile, 'mkdtemp', return_value=root), \
                        mock.patch.object(CHECK, 'trial_admissions', return_value={}), \
                        mock.patch.object(Path, 'read_text', autospec=True, return_value=metadata) as read, \
                        mock.patch.object(CHECK.os, 'uname', return_value=mock.Mock(machine=machine)), \
                        mock.patch.object(CHECK, 'source_identity', side_effect=RuntimeError) as identity, \
                        redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    umask = os.umask(0o077)
                    try:
                        self.assertEqual(CHECK.main(), 1)
                    finally:
                        os.umask(umask)
                    read.assert_called_once_with(Path('/etc/os-release'))
                    self.assertEqual(identity.call_count, int(admitted))
                if uses_rpm:
                    self.assertEqual(receipt.read_bytes(), b'queried')
            with self.subTest(route='manual', distro=distro, version=version, machine=machine,
                              rpm_arch=rpm_arch, rpm_status=rpm_status):
                receipt = binary / f'manual-{index}'
                result = subprocess.run(['bash', '-c', probe, 'bash', str(manual), distro, version, machine],
                                        env=dict(env, DISPLAY=':fixture', PROBE_RPM_RECEIPT=str(receipt)),
                                        capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 75 if admitted else 65, result.stderr)
                if uses_rpm:
                    self.assertEqual(receipt.read_bytes(), b'queried')
                if not admitted:
                    self.assertIn('real Zenity qualification requires Fedora', result.stderr)


class EvidenceTests(unittest.TestCase):
    def reject(self, row, reason):
        # Preserve Python containers as well as the distinct JSON boolean and number values.
        original = copy.deepcopy(row)
        encoded = json.dumps(original, sort_keys=True)
        with self.assertRaises(ValueError) as rejected:
            CHECK.validate_scenario(row)
        self.assertEqual(str(rejected.exception), reason)
        self.assertEqual(row, original)
        self.assertEqual(json.dumps(row, sort_keys=True), encoded)

    def test_complete_independent_witnesses(self):
        summary = complete_evidence()
        for row in summary['scenarios']:
            with self.subTest(scenario=row['scenario'], label=row['label']):
                CHECK.validate_scenario(row)
        CHECK.validate_evidence(summary)

    def test_every_required_observation_is_explicit(self):
        row = evidence()
        for key in row:
            with self.subTest(missing=key):
                missing = copy.deepcopy(row)
                del missing[key]
                reason = ('Missing empty native application scope' if key in ('process_scope', 'terminal_populated')
                          else 'Incomplete scenario evidence')
                self.reject(missing, reason)

    def test_terminal_observer_refuses_live_process_windows_and_privacy(self):
        privacy_refusal = 'Potential URL exposure in GUI diagnostics or retained state'
        witnesses = (
            ('observer_error', True, 'Process observation failed'),
            ('terminal_populated', True, 'Missing empty native application scope'),
            ('final_live', {'456': {'start': 12345, 'state': 'S'}}, 'Live process residue'),
            ('final_windows', [{'window': 101, 'title': 'qualification:success:progress'}], 'Mapped window residue'),
            ('url_in_argv', [{'pid': 456, 'url': 'https://secret.invalid/private-token'}], 'URL argument exposure'),
            ('diagnostics_clean', False, privacy_refusal),
            ('state_clean', False, privacy_refusal),
        )
        for key, value, reason in witnesses:
            with self.subTest(observation=key):
                row = evidence()
                row[key] = value
                with self.assertRaises(ValueError) as failure:
                    CHECK.validate_scenario(row)
                diagnostic = str(failure.exception)
                exposed = 'private-token' in diagnostic
                self.assertFalse(exposed, 'Terminal refusal included the private marker')
                self.assertTrue(diagnostic == reason, 'Unexpected terminal evidence refusal')

    def test_missing_observation_cannot_look_like_an_empty_inventory(self):
        for key, reason in (
            ('final_live', 'Live process residue'), ('final_windows', 'Mapped window residue'),
            ('url_in_argv', 'URL argument exposure'), ('events', 'Missing dialog evidence'),
            ('stage', 'Missing stage witness'),
        ):
            with self.subTest(observation=key):
                row = evidence()
                row[key] = None
                self.reject(row, reason)

    def test_boolean_and_string_values_cannot_impersonate_typed_evidence(self):
        for key, value, reason in (
            ('status', False, 'Missing collected GUI status'), ('status', '0', 'Missing collected GUI status'),
            ('output_present', 1, 'Invalid boolean evidence'), ('output_verified', 'yes', 'Invalid boolean evidence'),
            ('observer_error', 0, 'Invalid boolean evidence'),
            ('closure_ns', True, 'Semantic shutdown exceeded ten seconds'),
            ('exit_ns', '6000000000', 'Missing terminal timestamp'),
        ):
            with self.subTest(field=key, value=value):
                row = evidence()
                row[key] = value
                self.reject(row, reason)

    def test_exit_observation_follows_closure_within_deadline(self):
        for exit_ns in (4_999_999_999, 15_000_000_001):
            with self.subTest(exit_ns=exit_ns):
                row = evidence()
                row['exit_ns'] = exit_ns
                self.reject(row, 'Semantic shutdown exceeded ten seconds')

    def test_adapter_failure_cannot_be_relabelled_as_user_cancellation(self):
        row = evidence('cancel-transfer')
        row['events'].append(event('adapter-failed-before-rescue', 4_000_000_000))
        self.reject(row, 'Event adapter failed')

    def test_success_requires_media_verification_and_visible_success(self):
        for key in ('output_present', 'output_verified', 'result_published', 'result_discovered'):
            row = evidence()
            row[key] = False
            if key == 'result_published':
                row['partial_retained'] = True
            reason = ('GUI result-file boundary was not observed' if key == 'result_discovered'
                      else 'Success without the published GUI result and verified media')
            self.reject(row, reason)
        row = evidence()
        row['events'] = [item for item in row['events'] if item.get('classification') != 'success']
        self.reject(row, 'Success lacks an unambiguous real completion dialog')

    def test_error_and_success_dialogues_are_not_interchangeable(self):
        for scenario, classification in (('success', 'error'), ('error', 'success')):
            with self.subTest(scenario=scenario):
                row = evidence(scenario)
                row['events'].append(event('window-mapped', 4_500_000_000, dialog='question',
                                           classification=classification,
                                           title=f'qualification:{scenario}:question', window=103))
                reason = ('Success lacks an unambiguous real completion dialog' if scenario == 'success'
                          else 'False success dialog')
                self.reject(row, reason)

    def test_error_cannot_be_a_cancel_or_a_completed_download(self):
        for change in ({'status': 0}, {'status': 1}, {'status': 69}, {'status': 130},
                       {'status': 143}, {'output_present': True}):
            if change.get('status') == 0:
                row = evidence('success', label='error')
                row['scenario'] = 'error'
            else:
                row = evidence('error')
            row.update(change)
            if 'output_present' in change:
                row['partial_retained'] = True
                reason = 'Controlled HTTP failure unexpectedly produced media'
            else:
                reason = 'Error scenario did not report the expected media failure'
            self.reject(row, reason)
        row = evidence('error')
        row['events'] = [item for item in row['events'] if item['event'] != 'http-error-response']
        self.reject(row, 'Error scenario never reached its controlled HTTP failure')

    def test_passive_child_wait_requires_the_held_fault_action_and_remaining_budget(self):
        for case in ('status', 'timeout', 'wait-error', 'evidence-error', 'missing-child', 'other-child', 'no-action',
                     'no-response', 'wrong-window', 'unmapped-window', 'future-response', 'deadline', 'budget-spent',
                     'unrelated-wrapper', 'other-observer-error', 'other-origin', 'other-errno', 'other-operation',
                     'other-phase', 'other-source', 'incomplete-detail'):
            with self.subTest(case=case):
                row = evidence('cancel-ffmpeg')
                events = row['events']
                action = next(e for e in events if e.get('action') == 'cancel')
                response = next(e for e in events if e['event'] == 'dialog-result')
                window = next(e for e in events if e['event'] == 'window-mapped')
                seconds = 1_000_000_000
                clock = [7 * seconds, 9 * seconds]
                child = mock.Mock(spec=['wait'])
                passive = None if case == 'missing-child' else object() if case == 'other-child' else child
                native = ProcessLookupError(errno.EACCES if case == 'other-errno' else errno.ESRCH, 'fixture')
                native.origin = 'protocol' if case == 'other-origin' else 'native'
                native.detail = dict(complete=case != 'incomplete-detail', errno=native.errno,
                                     operation='cmdline_open' if case == 'other-operation' else 'cmdline_read',
                                     phase='protocol' if case == 'other-phase' else 'sample',
                                     source='descendant' if case == 'other-source' else 'registered')
                watch = SimpleNamespace(error=native, observer=SimpleNamespace(error=native, leaks={(41, 12)}))
                first = ValueError('Continuous process observation failed')
                first.__cause__ = native
                observed = mock.Mock(return_value=events)
                if case == 'unrelated-wrapper':
                    watch.error = ValueError()
                elif case == 'other-observer-error':
                    watch.observer.error = ValueError()
                elif case == 'no-action':
                    events.remove(action)
                elif case == 'no-response':
                    events.remove(response)
                elif case == 'wrong-window':
                    action['window'] += 1
                elif case == 'unmapped-window':
                    window['real_window'] = False
                elif case == 'future-response':
                    response['monotonic_ns'] = clock[0] + 1
                elif case == 'deadline':
                    clock[:] = [15 * seconds, 15 * seconds]
                elif case == 'budget-spent':
                    clock[1] = 16 * seconds
                elif case == 'evidence-error':
                    observed.side_effect = OSError(errno.EIO, 'fixture')
                elif case == 'timeout':
                    child.wait.side_effect = subprocess.TimeoutExpired('fixture', 6)
                elif case == 'wait-error':
                    child.wait.side_effect = ChildProcessError(errno.ECHILD, 'fixture')
                with mock.patch.object(CHECK.time, 'monotonic_ns', side_effect=clock):
                    CHECK.wait_after_progress_cancel(child, passive, watch, first, row['label'], row['closure_ns'], observed)
                if case in ('status', 'timeout', 'wait-error', 'evidence-error', 'no-action', 'no-response', 'wrong-window',
                            'unmapped-window', 'future-response', 'deadline', 'budget-spent'):
                    observed.assert_called_once_with()
                else:
                    observed.assert_not_called()
                if case in ('status', 'timeout', 'wait-error'):
                    child.wait.assert_called_once_with(timeout=6)
                else:
                    child.wait.assert_not_called()
                self.assertIs(first.__cause__, native)
                self.assertEqual(watch.observer.leaks, {(41, 12)})
                if case in ('evidence-error', 'timeout', 'wait-error'):
                    kind = {'evidence-error': 'OSError', 'timeout': 'TimeoutExpired', 'wait-error': 'ChildProcessError'}[case]
                    self.assertIn('Passive child observation: ' + kind, first.__notes__)

    def test_cancellation_is_bound_to_the_requested_active_stage(self):
        for scenario, stage in (('cancel-transfer', 'transfer_active'), ('cancel-ffmpeg', 'ffmpeg_active')):
            with self.subTest(scenario=scenario):
                row = evidence(scenario)
                row['stage'][stage] = False
                self.reject(row, 'Cancellation missed its active stage')
                row = evidence('success', label=scenario)
                row['scenario'] = scenario
                self.reject(row, 'Cancellation produced a false result')
                row = evidence(scenario)
                row['output_present'] = True
                self.reject(row, 'Unconfirmed retained media evidence is contradictory')

    def test_cancel_requires_causal_progress_window_and_dialog_response(self):
        for scenario in ('cancel-transfer', 'cancel-ffmpeg', 'cancel-success-race'):
            for mutation in ('wrong-event', 'boolean-window', 'wrong-window', 'wrong-title', 'before-closure', 'after-exit',
                             'missing-response', 'wrong-response-title', 'false-status', 'stale-response'):
                with self.subTest(scenario=scenario, mutation=mutation):
                    row = evidence(scenario)
                    action = next(item for item in row['events'] if item.get('action') == 'cancel')
                    response = next(item for item in row['events'] if item.get('event') == 'dialog-result')
                    if mutation == 'wrong-event':
                        action['event'] = 'window-close'
                    elif mutation == 'boolean-window':
                        window = next(item for item in row['events'] if item.get('event') == 'window-mapped')
                        window['window'] = 1
                        action['window'] = True
                    elif mutation == 'wrong-window':
                        action['window'] = 103
                    elif mutation == 'wrong-title':
                        action['title'] = 'qualification:other:progress'
                    elif mutation == 'before-closure':
                        action['monotonic_ns'] = row['closure_ns'] - 1
                    elif mutation == 'after-exit':
                        response['monotonic_ns'] = row['exit_ns'] + 1
                    elif mutation == 'missing-response':
                        row['events'].remove(response)
                    elif mutation == 'wrong-response-title':
                        response['title'] = 'qualification:other:progress'
                    elif mutation == 'false-status':
                        response['status'] = True
                    else:
                        response['monotonic_ns'] = action['monotonic_ns'] - 1
                    with self.assertRaisesRegex(ValueError, 'Cancel action and response'):
                        CHECK.validate_scenario(row)

    def test_signals_require_the_target_dialog_and_expected_status(self):
        for scenario in ('signal-entry', 'signal-progress'):
            with self.subTest(scenario=scenario):
                row = evidence(scenario)
                row['status'] = 130
                self.reject(row, 'Signal produced a false result')
                row = evidence(scenario)
                for item in row['events']:
                    if item['event'] == 'window-mapped':
                        item.update(dialog='question', title=f'qualification:{scenario}:question')
                reason = ('Signal window was not mapped before closure' if scenario == 'signal-entry'
                          else 'No real progress window')
                self.reject(row, reason)

    def test_progress_signal_requires_distinct_bounded_monotonic_values(self):
        for values, reason in (
            ([10, 10], 'Signal preceded observable transfer progress'), ([99, 10], 'Displayed progress moved backwards'),
            ([-1, 99], 'Invalid progress value'), ([10, 101], 'Invalid progress value'),
            ([True, 99], 'Invalid progress value'), ([], 'No observed progress protocol'),
        ):
            with self.subTest(values=values):
                row = evidence('signal-progress')
                row['events'] = [item for item in row['events'] if item['event'] != 'progress-value']
                row['events'].extend(event('progress-value', 2_000_000_000 + index, value=value)
                                     for index, value in enumerate(values))
                self.reject(row, reason)

    def test_mapped_window_requires_actual_capture_identity(self):
        for field, value, reason in (
            ('real_window', False, 'Missing real window identity'), ('window', True, 'Missing real window identity'),
            ('window', 0, 'Missing real window identity'),
            ('screenshot', '../outside.ppm', 'Missing captured window pixels'),
            ('screenshot_sha256', 'unverified', 'Missing captured window pixels'),
            ('width', 0, 'Invalid captured window geometry'), ('height', '200', 'Invalid captured window geometry'),
        ):
            with self.subTest(field=field, value=value):
                row = evidence()
                completion = next(item for item in row['events'] if item.get('classification') == 'success')
                completion[field] = value
                self.reject(row, reason)

    def test_signal_requires_visible_progress_before_closure(self):
        for mutation, reason in (
            ('missing-render', 'Signal preceded visibly rendered transfer progress'),
            ('late-render', 'Signal preceded visibly rendered transfer progress'),
            ('late-mapping', 'Signal window was not mapped before closure'),
        ):
            with self.subTest(mutation=mutation):
                row = evidence('signal-progress')
                if mutation == 'missing-render':
                    row['events'] = [item for item in row['events'] if item['event'] != 'progress-rendered']
                else:
                    kind = 'progress-rendered' if mutation == 'late-render' else 'window-mapped'
                    for item in row['events']:
                        if item['event'] == kind:
                            item['monotonic_ns'] = row['closure_ns'] + 1
                self.reject(row, reason)

    def test_new_download_requires_selection_then_fresh_entry_then_cancel(self):
        for mutation, reason in (
            ('no-selection', 'The completion choice does not match the attributed question'),
            ('wrong-status', 'New download did not causally open a fresh real entry'),
            ('no-entry', 'New download did not causally open a fresh real entry'),
            ('stale-entry', 'New download did not causally open a fresh real entry'),
            ('no-second-cancel', 'Second entry did not cancel cleanly'),
            ('cancel-before-entry', 'Second entry did not cancel cleanly'),
        ):
            with self.subTest(mutation=mutation):
                row = evidence('new-download')
                selected = next(item for item in row['events'] if item.get('selected_action') == 'new-download')
                entry = next(item for item in row['events'] if item['event'] == 'window-mapped'
                             and item.get('dialog') == 'entry')
                canceled = next(item for item in row['events'] if item['event'] == 'dialog-result'
                                and item.get('dialog') == 'entry')
                if mutation == 'no-selection':
                    row['events'].remove(selected)
                elif mutation == 'wrong-status':
                    selected['status'] = 2
                elif mutation == 'no-entry':
                    row['events'].remove(entry)
                elif mutation == 'stale-entry':
                    entry['monotonic_ns'] = selected['monotonic_ns'] - 1
                elif mutation == 'no-second-cancel':
                    row['events'].remove(canceled)
                else:
                    canceled['monotonic_ns'] = entry['monotonic_ns'] - 1
                self.reject(row, reason)

    def test_new_download_accepts_real_extra_button_status_but_not_boolean(self):
        row = evidence('new-download')
        selected = next(item for item in row['events'] if item.get('selected_action') == 'new-download')
        selected['status'] = 1
        CHECK.validate_scenario(row)
        selected['status'] = False
        self.reject(row, 'New download did not causally open a fresh real entry')

    def test_completion_choices_require_the_attributed_dialog_and_integer_status(self):
        question_error = 'completion choice does not match the attributed question'
        entry_error = 'Second entry did not cancel cleanly'
        for scenario in ('new-download', 'open-folder'):
            baseline = evidence(scenario)
            CHECK.validate_scenario(baseline)
            changes = [
                ('window-mapped', 'question', 'title', 'qualification:foreign:question', question_error),
                ('dialog-result', 'question', 'title', 'qualification:foreign:question', question_error),
                ('dialog-result', 'question', 'dialog', 'entry', question_error),
            ]
            if scenario == 'new-download':
                changes.extend([
                    ('window-mapped', 'entry', 'title', 'qualification:foreign:entry',
                     'New download did not causally open a fresh real entry'),
                    ('dialog-result', 'entry', 'title', 'qualification:foreign:entry', entry_error),
                    ('dialog-result', 'entry', 'status', True, entry_error),
                    ('dialog-result', 'entry', 'status', 1.0, entry_error),
                ])
            else:
                changes.extend([
                    ('dialog-result', 'question', 'status', False, 'causal Open folder button action'),
                    ('dialog-result', 'question', 'status', 0.0, 'causal Open folder button action'),
                ])
            for kind, dialog, field, value, reason in changes:
                with self.subTest(scenario=scenario, kind=kind, dialog=dialog, field=field, value=value):
                    row = copy.deepcopy(baseline)
                    target, = [item for item in row['events']
                               if item['event'] == kind and item.get('dialog') == dialog]
                    target[field] = value
                    with self.assertRaisesRegex(ValueError, reason):
                        CHECK.validate_scenario(row)

    def test_open_folder_preserves_the_viewer_until_gui_exit(self):
        for mutation, reason in (
            ('wrong-destination', 'Selected destination was not visibly opened'),
            ('no-folder', 'Selected destination was not visibly opened'),
            ('no-exit-observation', 'Selected folder did not survive GUI exit'),
            ('premature-close', 'Isolated file manager did not close after GUI exit'),
            ('no-close', 'Isolated file manager did not close after GUI exit'),
            ('no-selection', 'The completion choice does not match the attributed question'),
            ('wrong-location-property', 'Selected destination was not visibly opened'),
            ('viewer-failure', 'Isolated file manager did not close after GUI exit'),
            ('boolean-viewer-status', 'Isolated file manager did not close after GUI exit'),
        ):
            with self.subTest(mutation=mutation):
                row = evidence('open-folder')
                folder = next(item for item in row['events'] if item['event'] == 'folder-mapped')
                exited = next(item for item in row['events'] if item['event'] == 'folder-gui-exited')
                closed = next(item for item in row['events'] if item['event'] == 'folder-closed')
                if mutation == 'wrong-destination':
                    folder['destination_exact'] = False
                elif mutation == 'wrong-location-property':
                    folder['location_property_exact'] = False
                elif mutation == 'viewer-failure':
                    closed['viewer_status'] = 1
                elif mutation == 'boolean-viewer-status':
                    closed['viewer_status'] = False
                elif mutation == 'no-folder':
                    row['events'].remove(folder)
                elif mutation == 'no-exit-observation':
                    row['events'].remove(exited)
                elif mutation == 'premature-close':
                    closed['monotonic_ns'] = row['exit_ns'] - 1
                elif mutation == 'no-close':
                    row['events'].remove(closed)
                else:
                    row['events'] = [item for item in row['events'] if item.get('selected_action') != 'open-folder']
                self.reject(row, reason)

    def test_completion_race_preserves_each_valid_outcome(self):
        CHECK.validate_scenario(evidence('cancel-success-race', race_side='before-publication'))
        CHECK.validate_scenario(evidence('cancel-success-race', race_side='after-publication'))

    def test_completion_race_cannot_invent_attempts_or_false_failures(self):
        for mutation, reason in (
            ('early-attempt', 'Race attempt was not near completion'), ('no-attempt', 'Missing completion race attempt'),
            ('duplicate-attempt', 'Missing completion race attempt'), ('contradictory-attempt', 'Race skipped a real action'),
            ('no-cancel', 'Cancel action and response do not match the mapped progress window'),
            ('failure-status', 'Completion race produced a false failure'),
            ('canceled-published-result', 'Failure contradicts the published GUI result'),
            ('disappeared-without-action', 'Race skipped a real action'),
            ('cancel-before-attempt', 'Race never attempted a real Cancel action'),
            ('unverified-published-media', 'Published completion was misclassified'),
            ('missing-side', 'Missing publication race side'),
        ):
            with self.subTest(mutation=mutation):
                row = evidence('cancel-success-race')
                attempt = next(item for item in row['events'] if item['event'] == 'race-attempt')
                if mutation == 'early-attempt':
                    attempt['monotonic_ns'] = 2_900_000_000
                elif mutation == 'no-attempt':
                    row['events'].remove(attempt)
                elif mutation == 'duplicate-attempt':
                    row['events'].append(copy.deepcopy(attempt))
                elif mutation == 'contradictory-attempt':
                    attempt['action_after_complete'] = True
                elif mutation == 'no-cancel':
                    row['events'] = [item for item in row['events'] if item.get('action') != 'cancel']
                elif mutation == 'failure-status':
                    row.update(status=1, output_present=False, output_verified=False, result_published=False)
                    row['events'] = [item for item in row['events'] if item.get('classification') != 'success']
                elif mutation == 'canceled-published-result':
                    row['status'] = 130
                elif mutation == 'disappeared-without-action':
                    attempt.update(mapped=False, action_after_complete=True)
                elif mutation == 'cancel-before-attempt':
                    attempt['monotonic_ns'] += 2
                    for item in row['events']:
                        if item.get('action') == 'cancel':
                            item['monotonic_ns'] = attempt['monotonic_ns'] - 1
                elif mutation == 'unverified-published-media':
                    attempt['final_verified'] = False
                else:
                    del row['race_side']
                self.reject(row, reason)

    def test_prepublication_race_requires_live_ffmpeg_and_absent_result_record(self):
        for field, value in (('ffmpeg_active', False), ('result_published', True)):
            with self.subTest(field=field):
                row = evidence('cancel-success-race', race_side='before-publication')
                attempt = next(item for item in row['events'] if item['event'] == 'race-attempt')
                attempt[field] = value
                with self.assertRaisesRegex(ValueError, '^Race missed active remux before publication$'):
                    CHECK.validate_scenario(row)

    def test_native_partial_is_preserved_without_manufacturing_success(self):
        for scenario in ('cancel-ffmpeg', 'cancel-success-race'):
            for verified in (False, True):
                with self.subTest(scenario=scenario, decodable=verified):
                    row = evidence(scenario, race_side='before-publication')
                    row.update(output_present=True, output_verified=verified, partial_retained=True)
                    CHECK.validate_scenario(row)
                    row['result_published'] = True
                    row['partial_retained'] = False
                    self.reject(row, 'Failure contradicts the published GUI result')

    def test_no_media_action_cannot_claim_a_retained_partial(self):
        for scenario in ('error', 'signal-entry'):
            with self.subTest(scenario=scenario):
                row = evidence(scenario)
                row.update(output_present=True, partial_retained=True)
                reason = ('Controlled HTTP failure unexpectedly produced media' if scenario == 'error'
                          else 'Initial-entry signal unexpectedly launched media work')
                self.reject(row, reason)

    def test_summary_requires_every_scenario_and_ten_independent_race_trials(self):
        summary = complete_evidence()
        for index in (0, len(summary['scenarios']) - 1):
            with self.subTest(missing_trial=index):
                broken = copy.deepcopy(summary)
                del broken['scenarios'][index]
                with self.assertRaisesRegex(ValueError, r'^All eight ordinary cases and ten races are required\Z'):
                    CHECK.validate_evidence(broken)
        broken = copy.deepcopy(summary)
        # Rebuild the window events under the duplicate label. The opposite
        # race side supplies a different, individually valid trial with that label.
        duplicate_label = next(row['label'] for row in broken['scenarios']
                               if row.get('race_side') == 'before-publication')
        broken['scenarios'][-1] = evidence('cancel-success-race', duplicate_label, 'after-publication')
        with self.assertRaisesRegex(ValueError, r'^Repeated invocation label\Z'):
            CHECK.validate_evidence(broken)
        broken = copy.deepcopy(summary)
        broken['scenarios'][0] = evidence('error', 'second-error')
        with self.assertRaisesRegex(ValueError, r'^Incomplete scenario matrix\Z'):
            CHECK.validate_evidence(broken)
        broken = copy.deepcopy(summary)
        broken['scenarios'][-1] = evidence('cancel-success-race', 'extra-before', 'before-publication')
        with self.assertRaisesRegex(ValueError, r'^Both publication race sides need five trials\Z'):
            CHECK.validate_evidence(broken)
        for schema in (True, '1', 2):
            with self.subTest(schema=schema):
                broken = copy.deepcopy(summary)
                broken['schema'] = schema
                with self.assertRaisesRegex(ValueError, r'^Invalid qualification schema\Z'):
                    CHECK.validate_evidence(broken)

    def test_validation_remains_active_under_python_optimization(self):
        code = '''import importlib.util, sys
spec = importlib.util.spec_from_file_location("qualification", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
if sys.flags.optimize != 1:
    sys.exit("Expected Python optimization level 1")
try:
    module.validate_evidence({"schema": 1, "scenarios": []})
except ValueError as exc:
    if str(exc) != "All eight ordinary cases and ten races are required":
        sys.exit("Unexpected refusal of the empty scenario matrix")
else:
    sys.exit("Empty scenario matrix was accepted")
print("Observed the expected empty scenario matrix refusal")
'''
        completed = subprocess.run([sys.executable, '-I', '-B', '-O', '-c', code, str(DRIVER)],
                                   capture_output=True, timeout=10)
        self.assertEqual(completed.returncode, 0, 'Optimized validation child failed')
        self.assertTrue(completed.stdout == b'Observed the expected empty scenario matrix refusal\n',
                        'Missing or unexpected optimized validation receipt')


class AdapterFailureTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='zenity-evidence-contract-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.record = self.root / 'events.jsonl'
        self.destination = self.root / 'chosen'
        self.destination.mkdir()
        self.final = self.destination / 'qualified.mkv'
        self.final.write_bytes(b'fixture final file')
        environment = {
            'FIXTURE_AUTONOMOUS': '1', 'FIXTURE_LABEL': 'new-download',
            'FIXTURE_SCENARIO': 'new-download', 'FIXTURE_X11_EVENTS': str(self.record),
            'FIXTURE_REAL_ZENITY': '/unused/real-zenity',
            'FIXTURE_OUTPUT': str(self.destination),
            'FIXTURE_EXPECTED_FINAL': str(self.final),
        }
        patcher = mock.patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)

    def events(self):
        return [json.loads(line) for line in self.record.read_text().splitlines()]

    def success_args(self):
        return ['--question', '--no-markup', '--text=The download is complete.\n\nFile: ' + str(self.final)]

    def test_gui_admission_owns_both_pipe_ends_and_the_unreturned_child(self):
        for mode in ('spawn', 'spawn-and-close', 'write-close', 'read-close', 'bad-ack-and-close',
                     'write-close-and-kill', 'accepted'):
            with (self.subTest(mode=mode), tempfile.TemporaryFile() as admission,
                  tempfile.TemporaryFile() as log):
                reader, writer = os.pipe()
                ends = {reader: 'read', writer: 'write'}
                identities = {fd: os.fstat(fd) for fd in ends}
                closes = []
                first = PermissionError(errno.EACCES, 'fixture spawn refusal')
                close_error = OSError(errno.EIO, 'fixture close refusal')
                kill_error = PermissionError(errno.EPERM, 'fixture kill refusal')
                process = mock.Mock(spec=subprocess.Popen)
                if mode == 'write-close-and-kill':
                    process.kill.side_effect = kill_error

                def close(fd):
                    self.assertTrue(os.path.samestat(os.fstat(fd), identities[fd]))
                    self.assertNotIn(fd, closes)
                    closes.append(fd)
                    os.close(fd)
                    if ends[fd] == 'write' and mode in ('spawn-and-close', 'write-close', 'write-close-and-kill'):
                        raise close_error
                    if ends[fd] == 'read' and mode in ('read-close', 'bad-ack-and-close'):
                        raise close_error

                def spawn(command, *, pass_fds, env, stdout, stderr):
                    self.assertEqual(pass_fds, (writer, admission.fileno()))
                    self.assertEqual(command[3:7], ['qualification', str(writer), str(admission.fileno()), 'bash'])
                    self.assertIs(env, environment)
                    self.assertIs(stdout, log)
                    self.assertEqual(stderr, subprocess.STDOUT)
                    if mode.startswith('spawn'):
                        raise first
                    self.assertEqual(os.write(writer, b'X' if mode == 'bad-ack-and-close' else b'R'), 1)
                    return process

                environment = {}
                os_double = SimpleNamespace(pipe=lambda: (reader, writer), close=close, read=os.read)
                try:
                    with mock.patch.object(CHECK, 'os', os_double), mock.patch.object(
                            CHECK.subprocess, 'Popen', side_effect=spawn) as launched:
                        if mode == 'accepted':
                            self.assertIs(CHECK.launch_gui(environment, log, admission), process)
                        else:
                            with self.assertRaises(Exception) as caught:
                                CHECK.launch_gui(environment, log, admission)
                            if mode == 'bad-ack-and-close':
                                self.assertTrue(isinstance(caught.exception, ValueError), 'Expected a GUI admission refusal')
                                self.assertTrue(str(caught.exception) == 'GUI did not acknowledge cgroup admission',
                                                'Unexpected GUI admission refusal')
                            else:
                                expected = first if mode.startswith('spawn') else close_error
                                self.assertTrue(caught.exception is expected, 'Unexpected primary GUI admission failure')
                            if mode in ('spawn-and-close', 'bad-ack-and-close'):
                                side = 'write' if mode == 'spawn-and-close' else 'read'
                                self.assertTrue(getattr(caught.exception, '__notes__', ()) ==
                                                [f'GUI admission {side} close also failed (errno {errno.EIO}).'],
                                                'Unexpected GUI admission cleanup diagnostic')
                            if mode == 'write-close-and-kill':
                                self.assertTrue(caught.exception.__cause__ is kill_error, 'Unexpected GUI admission kill failure')
                    launched.assert_called_once()
                    self.assertCountEqual(closes, (reader, writer))
                    for fd in ends:
                        with self.assertRaises(OSError) as closed:
                            os.fstat(fd)
                        self.assertEqual(closed.exception.errno, errno.EBADF)
                    if mode == 'accepted' or mode.startswith('spawn'):
                        process.kill.assert_not_called()
                        process.wait.assert_not_called()
                    else:
                        process.kill.assert_called_once_with()
                        process.wait.assert_called_once()
                        deadline = process.wait.call_args.kwargs['timeout']
                        self.assertTrue(0 < deadline <= 5, 'GUI admission reaping must be bounded')
                finally:
                    for fd in ends:
                        if fd not in closes and os.path.samestat(os.fstat(fd), identities[fd]):
                            os.close(fd)

    def test_private_bus_refuses_an_unterminated_or_oversized_address_before_xwayland(self):
        for frame in (b'unix:path=/partial', b'unix:path=/' + b'a' * (4096 - len(b'unix:path=/')) + b'\n',
                      b'unix:\n', b'unix:path=/bad\x00address\n', b'unix:path=/one;unix:path=/two\n'):
            with self.subTest(length=len(frame)), tempfile.TemporaryFile() as pipe:
                pipe.write(frame)
                pipe.seek(0)
                bus = mock.Mock(stdout=pipe)
                bus.poll.return_value = 0
                with (mock.patch.object(ADAPTER.shutil, 'which', side_effect=lambda name: '/unused/' + name),
                      mock.patch.object(ADAPTER.subprocess, 'Popen',
                                        side_effect=[bus, AssertionError('Xwayland reached')]) as launch):
                    with self.assertRaisesRegex(RuntimeError, '^Invalid private D-Bus address$'):
                        ADAPTER.Session(self.root)
                self.assertEqual(launch.call_count, 1)
                self.assertEqual(launch.call_args.args[0][0], 'dbus-daemon')
                bus.wait.assert_called_once_with(timeout=10)

    def test_private_bus_accepts_a_complete_frame_at_the_size_limit(self):
        address = b'unix:path=/' + b'a' * (4095 - len(b'unix:path=/'))
        with tempfile.TemporaryFile() as stream:
            stream.write(address + b'\n')
            stream.seek(0)
            self.assertEqual(ADAPTER.read_bus_address(stream.fileno()), address.decode())

    def test_log_close_failure_keeps_each_launched_child_owned(self):
        for failed_name in ('events-bus.log', 'events-xwayland.log'):
            with self.subTest(log=failed_name), tempfile.TemporaryFile() as stream:
                stream.write(b'unix:path=/fixture\n')
                stream.seek(0)
                bus = mock.Mock(stdout=stream)
                server = mock.Mock()
                bus.poll.return_value = server.poll.return_value = None
                primary = OSError(errno.EIO, 'controlled log close')
                original = Path.open
                def open_log(path, *args, **kwargs):
                    if path.name != failed_name:
                        return original(path, *args, **kwargs)
                    log = mock.MagicMock()
                    log.close.side_effect = primary
                    log.__exit__.side_effect = primary
                    return log
                with (mock.patch.object(Path, 'open', open_log),
                      mock.patch.object(ADAPTER.shutil, 'which', side_effect=lambda name: '/unused/' + name),
                      mock.patch.object(ADAPTER.subprocess, 'Popen', side_effect=[bus, server]) as launch):
                    with self.assertRaises(OSError) as caught:
                        ADAPTER.Session(self.root)
                self.assertIs(caught.exception, primary)
                expected = [bus] if failed_name == 'events-bus.log' else [bus, server]
                self.assertEqual(launch.call_count, len(expected))
                self.assertTrue(stream.closed)
                for child in expected:
                    child.terminate.assert_called_once_with()
                    child.wait.assert_called_once_with(timeout=10)

    def test_xwayland_startup_retains_launch_error_when_both_pipe_closes_fail(self):
        primary = OSError(errno.EACCES, 'controlled Xwayland startup refusal')
        with tempfile.TemporaryFile() as stream:
            stream.write(b'unix:abstract=/fixture,guid=0123456789abcdef0123456789abcdef\n')
            stream.seek(0)
            bus = mock.Mock(stdout=stream)
            bus.poll.return_value = None
            with (mock.patch.object(ADAPTER.shutil, 'which', side_effect=lambda name: '/unused/' + name),
                  mock.patch.object(ADAPTER.subprocess, 'Popen', side_effect=[bus, primary]) as launch,
                  mock.patch.object(ADAPTER.os, 'pipe', return_value=(91, 92)) as pipe,
                  mock.patch.object(ADAPTER.os, 'close', side_effect=OSError(errno.EIO, 'controlled close')) as close):
                with self.assertRaises(OSError) as caught:
                    ADAPTER.Session(self.root)
            self.assertIs(caught.exception, primary)
            self.assertEqual(primary.__notes__, ['Closing the Xwayland readiness writer also failed',
                                                'Closing the Xwayland readiness reader also failed'])
            self.assertEqual([entry.args[0][0] for entry in launch.call_args_list], ['dbus-daemon', 'Xwayland'])
            self.assertEqual(launch.call_args.kwargs['pass_fds'], (92,))
            pipe.assert_called_once_with()
            self.assertEqual(close.call_args_list, [mock.call(92), mock.call(91)])
            bus.terminate.assert_called_once_with()
            bus.wait.assert_called_once_with(timeout=10)
            self.assertTrue(stream.closed)

    def test_private_bus_frame_uses_one_deadline_across_partial_reads(self):
        for replies in ((b'unix:', b'path=/fixture\n'), (b'unix:', None)):
            with self.subTest(replies=replies):
                # The first five bytes were delivered. The next readiness
                # check either supplies the terminator or expires the deadline.
                ready = [([32], [], []), ([32] if replies[1] is not None else [], [], [])]
                with (mock.patch.object(ADAPTER.time, 'monotonic', side_effect=[100.0, 100.25, 106.0, 106.1]),
                      mock.patch.object(ADAPTER.select, 'select', side_effect=ready) as wait,
                      mock.patch.object(ADAPTER.os, 'read', side_effect=replies) as read):
                    if replies[1] is None:
                        with self.assertRaisesRegex(RuntimeError, '^Private D-Bus readiness timeout$'):
                            ADAPTER.read_bus_address(32)
                    else:
                        self.assertEqual(ADAPTER.read_bus_address(32), 'unix:path=/fixture')
                self.assertEqual(wait.call_args_list, [mock.call([32], [], [], 9.75), mock.call([32], [], [], 4.0)])
                self.assertEqual(read.call_count, 1 if replies[1] is None else 2)
                self.assertTrue(all(args.args[0] == 32 and 0 < args.args[1] <= 4096 for args in read.call_args_list))

    def test_private_bus_refuses_a_complete_address_observed_after_its_deadline(self):
        with (mock.patch.object(ADAPTER.time, 'monotonic', side_effect=[11.0, 11.0, 21.25]),
              mock.patch.object(ADAPTER.select, 'select', return_value=([32], [], [])) as wait,
              mock.patch.object(ADAPTER.os, 'read', return_value=b'unix:path=/fixture\n') as read):
            with self.assertRaisesRegex(RuntimeError, '^Private D-Bus readiness timeout$'):
                ADAPTER.read_bus_address(32)
        wait.assert_called_once_with([32], [], [], 10.0)
        read.assert_called_once()
        fd, size = read.call_args.args
        self.assertEqual(fd, 32)
        self.assertGreater(size, 0)
        self.assertLessEqual(size, 4096)

    def test_failed_session_setup_preserves_first_error_during_cleanup(self):
        primary = OSError(errno.EACCES, 'fixture privately refused launch')
        secondary = RuntimeError('fixture private cleanup detail')
        with (mock.patch.object(ADAPTER.shutil, 'which', side_effect=lambda name: '/unused/' + name),
              mock.patch.object(ADAPTER.subprocess, 'Popen', side_effect=primary) as launch,
              mock.patch.object(ADAPTER.Session, 'close', side_effect=secondary) as close):
            with self.assertRaises(OSError) as caught:
                ADAPTER.Session(self.root)
        self.assertIs(caught.exception, primary)
        self.assertEqual(primary.__notes__, ['Dedicated graphical fixture cleanup also failed'])
        launch.assert_called_once()
        close.assert_called_once_with()

    def test_private_bus_pipe_close_keeps_the_failed_read_as_primary(self):
        primary = OSError(errno.EIO, 'controlled address read')
        bus = mock.Mock()
        bus.stdout.fileno.return_value = 71
        bus.stdout.close.side_effect = KeyboardInterrupt()
        bus.poll.return_value = 0
        with (mock.patch.object(ADAPTER.shutil, 'which', side_effect=lambda name: '/unused/' + name),
              mock.patch.object(ADAPTER.subprocess, 'Popen', return_value=bus) as launch,
              mock.patch.object(ADAPTER, 'read_bus_address', side_effect=primary) as read):
            with self.assertRaises(OSError) as caught:
                ADAPTER.Session(self.root)
        self.assertIs(caught.exception, primary)
        self.assertEqual(primary.__notes__, ['Closing the private D-Bus readiness pipe also failed'])
        launch.assert_called_once()
        read.assert_called_once_with(71)
        bus.stdout.close.assert_called_once_with()
        bus.wait.assert_called_once_with(timeout=10)

    def test_autonomous_window_close_keeps_the_refused_window_as_primary(self):
        self.record.touch(mode=0o600, exist_ok=False)
        for route in ('dialog', 'folder'):
            for close_fails in (False, True):
                with self.subTest(route=route, close=close_fails):
                    previous = self.events()
                    primary = PermissionError(errno.EACCES, 'private lookup detail')
                    secondary = OSError(errno.EIO, 'private X detail')
                    display = mock.Mock()
                    display.wait_window.side_effect = primary
                    if close_fails:
                        display.close.side_effect = secondary
                    child = mock.Mock(returncode=None)
                    child.poll.return_value = None
                    with (mock.patch.object(ADAPTER, 'Display', return_value=display),
                          mock.patch.object(ADAPTER.subprocess, 'Popen', return_value=child) as launch,
                          mock.patch.object(ADAPTER.shutil, 'which', return_value='/fixture/viewer'),
                          mock.patch.object(ADAPTER.signal, 'signal', return_value=signal.SIG_DFL) as handlers):
                        with self.assertRaises(PermissionError) as caught:
                            if route == 'dialog':
                                ADAPTER.autonomous_dialog(['--error'])
                            else:
                                ADAPTER.autonomous_open_folder([str(self.destination)])
                    self.assertIs(caught.exception, primary)
                    self.assertEqual(getattr(primary, '__notes__', []),
                                     ['Closing the dedicated adapter display also failed'] if close_fails else [])
                    records = self.events()
                    fresh = [(row.get('event'), row.get('title')) for row in records[len(previous):]]
                    expected_title = 'qualification:new-download:' + ('error' if route == 'dialog' else 'folder')
                    self.assertTrue(records[:len(previous)] == previous and
                                    fresh == [('adapter-failed-before-rescue', expected_title)],
                                    'Expected one new adapter failure receipt for this route')
                    title = 'qualification:new-download:error' if route == 'dialog' else self.destination.name
                    display.wait_window.assert_called_once_with(title)
                    display.close.assert_called_once_with()
                    launch.assert_called_once()
                    child.terminate.assert_called_once_with()
                    child.wait.assert_called_once_with(timeout=10)
                    if route == 'dialog':
                        self.assertEqual(handlers.call_args_list[-3:],
                                         [mock.call(sig, signal.SIG_DFL) for sig in
                                          (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)])
                    else:
                        handlers.assert_not_called()

    def test_autonomous_dialog_reaps_its_child_and_closes_both_owned_pipes(self):
        popen = subprocess.Popen
        for kind, fail_close in (('error', False), ('progress', False), ('progress', True)):
            with self.subTest(kind=kind, fail_close=fail_close):
                primary = PermissionError(errno.EACCES, 'fixture window lookup')
                display = mock.Mock()
                display.wait_window.side_effect = primary
                children, descriptors, closed = [], {}, []

                def launch(argv, **options):
                    self.assertEqual(argv, ['/unused/real-zenity', '--' + kind,
                                            '--title=qualification:new-download:' + kind])
                    child = popen([sys.executable, '-IB', '-c', 'import time; time.sleep(30)'], **options)
                    children.append(child)
                    for name in ('stdin', 'stdout'):
                        stream = getattr(child, name)
                        if stream is None:
                            continue
                        descriptors[name] = stream.fileno()

                        def close(*, name=name, real_close=stream.close):
                            real_close()
                            closed.append((name, child.returncode))
                            if fail_close:
                                raise OSError(errno.EIO, 'private close detail')

                        stream.close = close
                    return child

                try:
                    with (mock.patch.object(ADAPTER, 'Display', return_value=display),
                          mock.patch.object(ADAPTER.subprocess, 'Popen', side_effect=launch)):
                        with self.assertRaises(PermissionError) as caught:
                            ADAPTER.autonomous_dialog(['--' + kind])
                    self.assertIs(caught.exception, primary)
                    display.wait_window.assert_called_once_with('qualification:new-download:' + kind)
                    display.close.assert_called_once_with()
                    self.assertEqual(len(children), 1)
                    self.assertEqual(children[0].returncode, -signal.SIGTERM)
                    expected = ['stdin', 'stdout'] if kind == 'progress' else ['stdout']
                    self.assertEqual(sorted(descriptors), expected)
                    self.assertEqual(sorted(closed), [(name, -signal.SIGTERM) for name in expected])
                    self.assertCountEqual(getattr(primary, '__notes__', []),
                                          ['Closing the dialog ' + name + ' also failed' for name in expected]
                                          if fail_close else [])
                    for fd in descriptors.values():
                        with self.assertRaises(OSError) as absent:
                            os.fstat(fd)
                        self.assertEqual(absent.exception.errno, errno.EBADF)
                finally:
                    for child in children:
                        if child.poll() is None:
                            child.kill()
                            child.wait(timeout=3)
                        for stream in (child.stdin, child.stdout):
                            if stream is not None and not stream.closed:
                                try:
                                    stream.close()
                                except OSError:
                                    pass

    def test_autonomous_progress_preserves_the_dialog_status_after_pipe_refusal(self):
        child_code = ('import os, select, sys\n'
                      'gate = int(sys.argv[1])\n'
                      'if not select.select([gate], [], [], 5)[0]: sys.exit(72)\n'
                      'if os.read(gate, 1) != b"G": sys.exit(71)\n'
                      'os.close(0)\n'
                      'os.write(1, b"Rowned-output")\n'
                      'sys.exit(1)\n')
        for close_error in (None, OSError(errno.EIO, 'controlled close'),
                            BrokenPipeError(errno.EPIPE, 'independent raw close')):
            with self.subTest(close_error=close_error):
                start = len(self.events()) if self.record.exists() else 0
                gate_read, gate_write = os.pipe()
                with (os.fdopen(gate_read, 'rb', buffering=0) as gate,
                      os.fdopen(gate_write, 'wb', buffering=0) as release, tempfile.TemporaryFile() as frames,
                      subprocess.Popen([sys.executable, '-IB', '-c', child_code, str(gate.fileno())],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       pass_fds=(gate.fileno(),)) as child):
                    try:
                        gate.close()
                        frames.write(b'42\n')
                        frames.seek(0)
                        output = io.BytesIO()
                        streams = SimpleNamespace(stdin=SimpleNamespace(buffer=frames, fileno=frames.fileno),
                                                  stdout=SimpleNamespace(buffer=output))
                        display = mock.Mock()
                        display.capture.return_value = {}
                        poll = child.poll
                        raw = child.stdin.raw
                        write, close = raw.write, raw.close
                        refused = []

                        def poll_and_release():
                            status = poll()
                            if status is None and not release.closed:
                                release.write(b'G')
                                release.close()
                                self.assertTrue(select.select([child.stdout], [], [], 3)[0])
                                self.assertEqual(os.read(child.stdout.fileno(), 1), b'R')
                            return status

                        def write_frame(data):
                            try:
                                return write(data)
                            except BrokenPipeError as error:
                                refused.append((bytes(data), error.errno))
                                raise

                        def close_pipe():
                            if not raw.closed:
                                close()
                                if close_error is not None:
                                    raise close_error

                        with (mock.patch.object(ADAPTER, 'sys', streams),
                              mock.patch.object(ADAPTER, 'Display', return_value=display),
                              mock.patch.object(ADAPTER.subprocess, 'Popen', return_value=child) as launch,
                              mock.patch.object(child, 'poll', side_effect=poll_and_release),
                              mock.patch.object(child, 'wait', wraps=child.wait) as waited,
                              mock.patch.object(raw, 'write', side_effect=write_frame),
                              mock.patch.object(raw, 'close', side_effect=close_pipe)):
                            if close_error is None:
                                self.assertEqual(ADAPTER.autonomous_dialog(['--progress']), 1)
                            else:
                                with self.assertRaises(OSError) as caught:
                                    ADAPTER.autonomous_dialog(['--progress'])
                                self.assertIs(caught.exception, close_error)
                            waited.assert_called_once_with(timeout=10)
                            launch.assert_called_once_with(['/unused/real-zenity', '--progress',
                                                           '--title=qualification:new-download:progress'],
                                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE)
                        self.assertEqual(child.returncode, 1)
                        self.assertTrue(child.stdout.closed and child.stdin.closed)
                    finally:
                        if child.poll() is None:
                            child.kill()
                        child.wait(timeout=3)
                self.assertEqual(refused, [(b'42\n', errno.EPIPE)])
                self.assertEqual(output.getvalue(), b'owned-output')
                self.assertEqual([(row['event'], row.get('status')) for row in self.events()[start:]],
                                 [('window-mapped', None), ('dialog-result', 1)])

    def test_autonomous_dialog_restores_each_acquired_signal_handler(self):
        signals = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
        for refusal in ('install-int', 'restore-hup'):
            with self.subTest(refusal=refusal):
                original = {number: signal.getsignal(number) for number in signals}
                install, restore = [], []
                mapping_error = PermissionError(errno.EACCES, 'fixture window lookup')
                handler_error = OSError(errno.EIO, 'fixture signal table')
                display = mock.Mock()
                display.wait_window.side_effect = mapping_error
                child = mock.Mock(returncode=9, stdin=None, stdout=io.BytesIO())
                child.poll.return_value = 9
                set_handler = signal.signal

                def change(number, value):
                    if value is original[number]:
                        restore.append(number)
                        if refusal == 'restore-hup' and number == signal.SIGHUP:
                            raise handler_error
                    else:
                        install.append(number)
                        if refusal == 'install-int' and number == signal.SIGINT:
                            raise handler_error
                    return set_handler(number, value)

                try:
                    with (mock.patch.object(ADAPTER, 'Display', return_value=display),
                          mock.patch.object(ADAPTER.subprocess, 'Popen', return_value=child),
                          mock.patch.object(ADAPTER.signal, 'signal', side_effect=change)):
                        with self.assertRaises(OSError) as caught:
                            ADAPTER.autonomous_dialog(['--error'])
                    if refusal == 'install-int':
                        self.assertIs(caught.exception, handler_error)
                        self.assertEqual(install, list(signals[:2]))
                        self.assertEqual(restore, [signal.SIGHUP])
                        display.wait_window.assert_not_called()
                    else:
                        self.assertIs(caught.exception, mapping_error)
                        self.assertEqual(install, list(signals))
                        self.assertEqual(restore, list(signals))
                        self.assertEqual(mapping_error.__notes__, ['Closing the SIGHUP handler also failed'])
                        display.wait_window.assert_called_once_with('qualification:new-download:error')
                    for number, handler in original.items():
                        self.assertEqual(signal.getsignal(number) is handler,
                                         not (refusal == 'restore-hup' and number == signal.SIGHUP))
                    self.assertTrue(child.stdout.closed)
                finally:
                    for number, handler in original.items():
                        set_handler(number, handler)

    def test_failed_adapter_receipt_preserves_the_operation_that_failed(self):
        for route in ('dialog', 'folder', 'dialog-signal'):
            for journal_fails in (False, True):
                with self.subTest(route=route, journal_fails=journal_fails):
                    primary = (ADAPTER.DialogSignal(signal.SIGTERM) if route == 'dialog-signal'
                               else PermissionError(errno.EACCES, 'private display details'))
                    secondary = OSError(errno.EIO, 'private journal details')
                    child = SimpleNamespace(returncode=9, poll=mock.Mock(return_value=9), stdin=None,
                                            stdout=None if route == 'folder' else io.BytesIO())
                    result = None
                    observed_error = None
                    with (mock.patch.object(ADAPTER.shutil, 'which', return_value='/unused/nautilus'),
                          mock.patch.object(ADAPTER.subprocess, 'Popen', return_value=child) as launch,
                          mock.patch.object(ADAPTER.signal, 'signal', return_value=signal.SIG_DFL),
                          mock.patch.object(ADAPTER, 'Display', side_effect=primary) as display,
                          mock.patch.object(ADAPTER, 'record_event',
                                            side_effect=secondary if journal_fails else None) as journal):
                        if route == 'dialog-signal' and not journal_fails:
                            result = ADAPTER.autonomous_dialog(['--error'])
                        else:
                            with self.assertRaises(OSError) as caught:
                                if route == 'folder':
                                    ADAPTER.autonomous_open_folder([str(self.destination)])
                                else:
                                    ADAPTER.autonomous_dialog(['--error'])
                            observed_error = caught.exception
                    launch.assert_called_once()
                    display.assert_called_once_with()
                    child.poll.assert_called_once_with()
                    if route == 'folder':
                        journal.assert_called_once_with(str(self.record), event='adapter-failed-before-rescue',
                                                        title='qualification:new-download:folder', viewer_phase='window-map',
                                                        viewer_status=9, quit_client_status=None)
                    else:
                        fields = dict(title='qualification:new-download:error', dialog='error', classification='error')
                        if route == 'dialog-signal':
                            journal.assert_called_once_with(str(self.record), event='dialog-signal',
                                                            signal=signal.SIGTERM, **fields)
                        else:
                            journal.assert_called_once_with(str(self.record), event='adapter-failed-before-rescue',
                                                            adapter_phase='display-open', adapter_category='OSError',
                                                            **fields)
                    if route == 'dialog-signal' and not journal_fails:
                        self.assertEqual(result, 143)
                    else:
                        expected = secondary if route == 'dialog-signal' else primary
                        self.assertIs(observed_error, expected)
                        notes = (['Could not record the private graphical adapter failure']
                                 if route != 'dialog-signal' and journal_fails else [])
                        self.assertEqual(getattr(observed_error, '__notes__', []), notes)

    def test_initial_paint_must_belong_to_one_mapped_window(self):
        title = 'qualification:new-download:error'
        for outcome in ('painted', 'uniform', 'replaced', 'ambiguous', 'x-error'):
            with self.subTest(outcome=outcome):
                self.record.unlink(missing_ok=True)
                child = SimpleNamespace(returncode=1, poll=mock.Mock(return_value=1),
                                        communicate=mock.Mock(return_value=(b'', None)),
                                        stdin=None, stdout=io.BytesIO())
                display = ADAPTER.Display.__new__(ADAPTER.Display)
                display.display = 11
                display.wait_window = mock.Mock(return_value=17)
                display.action, display.close = mock.Mock(), mock.Mock()
                first = [dict(title=title, window=17)]
                other = [dict(title=title, window=18)]
                later = {'replaced': other, 'ambiguous': first + other}.get(outcome, first)
                display.mapped_windows = mock.Mock(side_effect=[first, later])
                display.x = mock.Mock(spec_set=['XGetWindowAttributes', 'XGetImage', 'XGetPixel', 'XDestroyImage'])
                image = ctypes.pointer(ADAPTER.Image(red_mask=0xff0000, green_mask=0xff00, blue_mask=0xff))
                display.x.XGetImage.return_value = image
                display.x.XGetPixel.side_effect = [0, 0, 0, 0xff0000]
                fault = RuntimeError('private display diagnostic')
                display.synchronize = mock.Mock(side_effect=fault if outcome == 'x-error' else None)

                def dimensions(handle, window, pointer):
                    self.assertEqual((handle, window), (11, 17))
                    pointer._obj.width, pointer._obj.height = 2, 1
                    return 1

                display.x.XGetWindowAttributes.side_effect = dimensions
                clock = [21.0]

                def advance(delay):
                    clock[0] += 15 if outcome == 'uniform' else delay

                with (mock.patch.object(ADAPTER, 'Display', return_value=display),
                      mock.patch.object(ADAPTER.subprocess, 'Popen', return_value=child) as launch,
                      mock.patch.object(ADAPTER.time, 'monotonic', side_effect=lambda: clock[0]),
                      mock.patch.object(ADAPTER.time, 'sleep', side_effect=advance) as pause,
                      mock.patch.object(ADAPTER.sys, 'stdout', SimpleNamespace(buffer=io.BytesIO()))):
                    if outcome == 'painted':
                        self.assertEqual(ADAPTER.autonomous_dialog(['--error']), 1)
                    else:
                        with self.assertRaises(RuntimeError) as caught:
                            ADAPTER.autonomous_dialog(['--error'])
                launch.assert_called_once()
                display.close.assert_called_once_with()
                self.assertTrue(child.stdout.closed)
                self.assertEqual(display.x.XDestroyImage.call_args_list,
                                 [mock.call(image)] * (2 if outcome == 'painted' else 1))
                if outcome == 'painted':
                    mapped, terminal = self.events()
                    self.assertEqual((mapped['event'], mapped['window'], mapped['initial_uniform_frames']),
                                     ('window-mapped', 17, 1))
                    pixels = b'P6\n2 1\n255\n' + bytes((0, 0, 0, 255, 0, 0))
                    self.assertEqual((self.root / mapped['screenshot']).read_bytes(), pixels)
                    self.assertEqual(mapped['screenshot_sha256'], hashlib.sha256(pixels).hexdigest())
                    self.assertEqual(terminal['status'], 1)
                    display.action.assert_called_once_with(title, 'window-close', str(self.record),
                                                           extra_buttons=0, expected_window=17)
                    child.communicate.assert_called_once_with(timeout=10)
                else:
                    failure, = self.events()
                    self.assertEqual((failure['event'], failure['adapter_phase']),
                                     ('adapter-failed-before-rescue', 'first-paint'))
                    self.assertEqual(failure['adapter_category'],
                                     'UnpaintedWindow' if outcome == 'uniform' else 'RuntimeError')
                    self.assertNotIn('private display diagnostic', self.record.read_text())
                    if outcome == 'x-error':
                        self.assertIs(caught.exception, fault)
                        pause.assert_not_called()
                    elif outcome == 'uniform':
                        self.assertIsInstance(caught.exception, ADAPTER.UnpaintedWindow)
                    else:
                        self.assertIn('window identity', str(caught.exception))
                    display.action.assert_not_called()
                    child.communicate.assert_not_called()

    def test_first_frame_deadline_and_identity_hold_through_input(self):
        title = 'qualification:new-download:error'
        for fault in ('map', 'frame', 'before-action'):
            with self.subTest(fault=fault):
                self.record.unlink(missing_ok=True)
                now = [30.0]
                child = SimpleNamespace(returncode=1, poll=mock.Mock(return_value=1),
                                        communicate=mock.Mock(return_value=(b'', None)),
                                        stdin=None, stdout=io.BytesIO())
                display = ADAPTER.Display.__new__(ADAPTER.Display)
                display.close, display.x = mock.Mock(), mock.Mock()
                display.display, display.synchronize = 11, mock.Mock()
                display.x.XInternAtom.return_value = 1
                display.mapped_windows = mock.Mock(return_value=[dict(title=title, window=18)])

                def map_dialog(_title):
                    now[0] += 15 if fault == 'map' else 14.99
                    return 17

                def paint(_title, _record, *, expected_window):
                    self.assertEqual(expected_window, 17)
                    if fault == 'frame':
                        now[0] += .11
                    return dict(window=17, real_window=True)

                display.wait_window = mock.Mock(side_effect=map_dialog)
                display.capture = mock.Mock(side_effect=paint)
                with (mock.patch.object(ADAPTER, 'Display', return_value=display),
                      mock.patch.object(ADAPTER.subprocess, 'Popen', return_value=child),
                      mock.patch.object(ADAPTER.time, 'monotonic', side_effect=lambda: now[0])):
                    if fault == 'before-action':
                        with self.assertRaisesRegex(AssertionError, 'changed before input'):
                            ADAPTER.autonomous_dialog(['--error'])
                    else:
                        with self.assertRaisesRegex(TimeoutError, 'first paint'):
                            ADAPTER.autonomous_dialog(['--error'])
                display.wait_window.assert_called_once_with(title)
                self.assertEqual(display.capture.call_count, int(fault != 'map'))
                self.assertEqual(display.mapped_windows.call_count, int(fault == 'before-action'))
                self.assertEqual(self.events()[-1]['event'], 'adapter-failed-before-rescue')
                self.assertFalse(any(row['event'] == 'input-action' for row in self.events()))
                display.x.XSendEvent.assert_not_called()
                child.communicate.assert_not_called()

    def test_capture_disposes_only_the_image_allocated_before_xsync_failed(self):
        for allocated in (True, False):
            with self.subTest(allocated=allocated):
                display = ADAPTER.Display.__new__(ADAPTER.Display)
                display.display = object()
                display.wait_window = mock.Mock(return_value=17)
                display.x = mock.Mock(spec_set=['XGetWindowAttributes', 'XGetImage', 'XDestroyImage'])
                image = ctypes.pointer(ADAPTER.Image()) if allocated else ctypes.POINTER(ADAPTER.Image)()
                display.x.XGetImage.return_value = image
                primary = RuntimeError('controlled X error')
                display.synchronize = mock.Mock(side_effect=primary)

                def dimensions(handle, window, pointer):
                    self.assertIs(handle, display.display)
                    self.assertEqual(window, 17)
                    pointer._obj.width = pointer._obj.height = 2
                    return 1

                display.x.XGetWindowAttributes.side_effect = dimensions
                with self.assertRaises(RuntimeError) as caught:
                    display.capture('qualification:fixture:progress', self.record)
                self.assertIs(caught.exception, primary)
                display.synchronize.assert_called_once_with()
                self.assertEqual(display.x.XGetImage.call_count, 1)
                if allocated:
                    display.x.XDestroyImage.assert_called_once_with(image)
                else:
                    display.x.XDestroyImage.assert_not_called()
                self.assertEqual(list(self.root.glob('*.ppm')), [])

    def test_session_reaps_all_own_children_if_rescue_evidence_fails(self):
        receipt = self.root / 'fixture-cleanup.jsonl'
        receipt.mkdir()
        for rescue_fails in (False, True):
            with self.subTest(rescue_fails=rescue_fails):
                session = ADAPTER.Session.__new__(ADAPTER.Session)
                session.root = self.root
                session.original_display = ':previous'
                session.display = None
                timed, other = (mock.create_autospec(subprocess.Popen, instance=True, spec_set=True)
                                for _ in range(2))
                session.children = [other, timed]
                timed.poll.return_value = other.poll.return_value = None
                primary = subprocess.TimeoutExpired(['fixture'], 10)
                timed.wait.side_effect = [primary, OSError(errno.EIO, 'private rescue') if rescue_fails else 0]
                other.wait.return_value = 0
                with mock.patch.dict(os.environ, DISPLAY=':fixture'):
                    with self.assertRaisesRegex(RuntimeError, 'Dedicated graphical fixture cleanup failed') as caught:
                        session.close()
                    self.assertEqual(os.environ['DISPLAY'], ':previous')
                self.assertIs(caught.exception.__cause__, primary)
                phases = ['rescue evidence'] + (['child rescue'] if rescue_fails else [])
                self.assertEqual(caught.exception.__notes__,
                                 ['Secondary graphical cleanup failure during ' + phase for phase in phases])
                timed.terminate.assert_called_once_with()
                timed.kill.assert_called_once_with()
                self.assertEqual(timed.wait.call_args_list, [mock.call(timeout=10)] * 2)
                other.terminate.assert_called_once_with()
                other.wait.assert_called_once_with(timeout=10)
                other.kill.assert_not_called()

    def test_real_live_child_failure_is_recorded_before_rescue(self):
        # The child is genuinely alive until the adapter rescues it. Capturing
        # evidence after terminate would miss the original failing state.
        real_popen = subprocess.Popen
        children = []
        observed = []

        def start_child(*_args, **_kwargs):
            child = real_popen([sys.executable, '-I', '-B', '-c',
                               'import sys; sys.stdin.buffer.read()'],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            children.append(child)
            real_terminate = child.terminate

            def observe_rescue():
                self.assertIsNone(child.poll(), 'failure witness was collected after child exit')
                observed.append(self.events()[-1]['event'])
                real_terminate()

            child.terminate = observe_rescue
            return child

        display = mock.Mock()
        display.wait_window.side_effect = RuntimeError('injected mapping failure')
        try:
            with mock.patch.object(ADAPTER.subprocess, 'Popen', side_effect=start_child), \
                    mock.patch.object(ADAPTER, 'Display', return_value=display):
                with self.assertRaisesRegex(RuntimeError, 'injected mapping failure'):
                    ADAPTER.autonomous_dialog(self.success_args())
            self.assertEqual(observed, ['adapter-failed-before-rescue'])
            self.assertEqual(len(children), 1)
            self.assertIsNotNone(children[0].poll())
            self.assertFalse(any(item['event'] == 'dialog-result' for item in self.events()))
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                child.communicate(timeout=5)

    def test_completion_replies_match_the_gui(self):
        new = b'New download'
        replies = ((0, new, True), (1, new + b'\n\n', True), (5, new, False), (42, new, False),
                   (0, new + b' \n', False), (1, b'\t' + new, False),
                   (0, new + b'\r\n', False), (1, b'\n' + new, False))
        folders = ((0, b'\n\n', True), (1, b'', False), (0, b' \n', False),
                   (0, b'\t\n', False), (0, b'\r\n', False))
        for autonomous, action, cases in (('0', 'new-download', replies), ('1', 'new-download', replies),
                                          ('1', 'open-folder', folders)):
            env = dict(FIXTURE_AUTONOMOUS=autonomous, FIXTURE_LABEL=action, FIXTURE_SCENARIO=action)
            marker = self.root / (action + '.new-download')
            for status, reply, valid in cases:
                self.record.unlink(missing_ok=True)
                marker.unlink(missing_ok=True)
                child = mock.Mock(returncode=status, stdout=io.BytesIO(), stdin=None)
                child.poll.return_value = status
                child.communicate.return_value = (reply, None)
                display = mock.Mock()
                display.action.return_value = 102
                display.capture.return_value = {'window': 102, 'real_window': True}
                output = io.BytesIO()
                with (self.subTest(autonomous=autonomous, action=action, status=status, reply=reply),
                      mock.patch.dict(os.environ, env), mock.patch.object(ADAPTER, 'Display', return_value=display),
                      mock.patch.object(ADAPTER.subprocess, 'Popen', return_value=child),
                      redirect_stdout(SimpleNamespace(buffer=output))):
                    if valid:
                        self.assertEqual(ADAPTER.dialog(self.success_args()), status)
                    else:
                        with self.assertRaisesRegex(AssertionError, 'New download|Open folder'):
                            ADAPTER.dialog(self.success_args())
                        self.assertEqual(self.events()[-1]['event'], 'adapter-failed-before-rescue')
                    self.assertEqual(output.getvalue(), reply if valid else b'')
                    self.assertEqual(marker.exists(), valid and action == 'new-download')
                    if autonomous == '0':
                        result, = (row for row in self.events() if row['event'] == 'dialog-result')
                        self.assertEqual(result['status'], status)
                        self.assertEqual(result['selected_new_download'], valid or status in (5, 42))

    def test_zero_exit_without_selected_new_download_is_failure(self):
        # A real successful process exit cannot manufacture the selected
        # completion button's output, even if the input adapter accepted keys.
        real_popen = subprocess.Popen
        children = []

        def start_child(*_args, **_kwargs):
            child = real_popen([sys.executable, '-I', '-B', '-c',
                               'print("unselected completion action")'],
                              stdout=subprocess.PIPE)
            children.append(child)
            return child

        display = mock.Mock()
        display.capture.return_value = {'window': 102, 'real_window': True}
        try:
            with mock.patch.object(ADAPTER.subprocess, 'Popen', side_effect=start_child), \
                    mock.patch.object(ADAPTER, 'Display', return_value=display):
                with self.assertRaisesRegex(AssertionError, 'New download'):
                    ADAPTER.autonomous_dialog(self.success_args())
            self.assertEqual(self.events()[-1]['event'], 'adapter-failed-before-rescue')
            self.assertFalse((self.root / 'new-download.new-download').exists())
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                child.communicate(timeout=5)

    def test_folder_route_rejects_wrong_directory_before_launch(self):
        other_parent = self.root / 'other'
        other_parent.mkdir()
        wrong = other_parent / self.destination.name
        wrong.mkdir()
        alias = self.root / 'alias'
        alias.symlink_to(self.destination, target_is_directory=True)
        for arguments in ([str(wrong)], [str(alias)], [], [str(self.destination), str(wrong)]):
            with self.subTest(arguments=arguments), \
                    mock.patch.object(ADAPTER.subprocess, 'Popen') as popen, \
                    mock.patch.object(ADAPTER.shutil, 'which', return_value='/unused/nautilus'):
                with self.assertRaisesRegex(AssertionError, 'exact selected directory'):
                    ADAPTER.autonomous_open_folder(arguments)
                popen.assert_not_called()
                self.assertEqual(self.events()[-1]['event'], 'adapter-failed-before-rescue')

    def test_folder_closure_failure_identifies_operation_before_rescue(self):
        release = self.root / 'new-download.viewer-release'
        release.touch()
        marker = 'private-probe-value'
        for phase in ('window-close-x11', 'window-disappearance', 'quit-client', 'primary-wait', 'primary-status'):
            with self.subTest(phase=phase):
                self.record.unlink(missing_ok=True)
                process = mock.Mock(returncode=None)
                process.poll.side_effect = lambda: process.returncode
                display = mock.Mock()
                display.capture.return_value = {'real_window': True}

                def fail():
                    raise OSError(errno.EIO, marker)

                def action(*_):
                    if phase == 'window-close-x11':
                        fail()

                def mapped():
                    if phase == 'window-disappearance':
                        fail()
                    return []

                def run(command, **_):
                    if command[0] == 'gdbus':
                        return subprocess.CompletedProcess(command, 0, stdout='(<[' + repr(self.destination.as_uri()) + ']>,)')
                    self.assertEqual(command, ['/unused/nautilus', '--quit'])
                    if phase == 'quit-client':
                        fail()
                    return subprocess.CompletedProcess(command, 255)

                def wait(*, timeout):
                    if phase == 'primary-wait' and not process.terminate.called:
                        fail()
                    process.returncode = 19 if phase == 'primary-status' else 0

                before_cleanup = []
                def terminate():
                    before_cleanup.append(self.events()[-1])

                display.action.side_effect = action
                display.mapped_windows.side_effect = mapped
                process.wait.side_effect = wait
                process.terminate.side_effect = terminate
                with (mock.patch.object(ADAPTER.shutil, 'which', return_value='/unused/nautilus'),
                      mock.patch.object(ADAPTER.subprocess, 'Popen', return_value=process),
                      mock.patch.object(ADAPTER.subprocess, 'run', side_effect=run),
                      mock.patch.object(ADAPTER, 'Display', return_value=display)):
                    if phase == 'primary-status':
                        with self.assertRaisesRegex(AssertionError, 'Isolated file manager failed'):
                            ADAPTER.autonomous_open_folder([str(self.destination)])
                    else:
                        with self.assertRaises(OSError) as caught:
                            ADAPTER.autonomous_open_folder([str(self.destination)])
                        self.assertEqual(caught.exception.errno, errno.EIO)
                display.action.assert_called_once_with(self.destination.name, 'window-close', str(self.record))
                events = self.events()
                terminal = events[-1]
                self.assertEqual(terminal['event'], 'adapter-failed-before-rescue')
                self.assertEqual(terminal['viewer_phase'], phase)
                self.assertEqual(terminal['viewer_status'], 19 if phase == 'primary-status' else None)
                self.assertEqual(terminal['quit_client_status'], 255 if phase in ('primary-wait', 'primary-status') else None)
                self.assertNotIn(marker, json.dumps(terminal))
                self.assertNotIn(str(self.destination), json.dumps(terminal))
                self.assertFalse(any(event['event'] == 'folder-closed' for event in events))
                display.close.assert_called_once_with()
                self.assertEqual(before_cleanup, [] if phase == 'primary-status' else [terminal])

    def test_new_download_entry_marker_routes(self):
        for route, autonomous in (('multi', '0'), ('autonomous', '1')):
            directory = self.root / route
            directory.mkdir(mode=0o700)
            marker = directory / 'new-download.new-download'
            env = dict(FIXTURE_AUTONOMOUS=autonomous, FIXTURE_X11_EVENTS=str(directory / 'events'),
                       FIXTURE_URL='controlled entry')
            launch_error = RuntimeError('controlled dialog launch')
            with (self.subTest(route=route), mock.patch.dict(os.environ, env),
                  mock.patch.object(ADAPTER.subprocess, 'Popen', side_effect=launch_error) as launch):
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(ADAPTER.dialog(['--entry']), 0)
                self.assertTrue(output.getvalue() == 'controlled entry\n', 'Missing initial entry response')
                launch.assert_not_called()

                pipe_error = BrokenPipeError(errno.EPIPE, 'controlled response failure')
                with (redirect_stdout(mock.Mock(write=mock.Mock(side_effect=pipe_error))),
                      self.assertRaises(BrokenPipeError) as stopped):
                    ADAPTER.dialog(['--entry'])
                self.assertTrue(stopped.exception is pipe_error, 'The entry response lost its write failure')
                self.assertTrue(str(marker) not in ''.join(traceback.format_exception(stopped.exception)),
                                'The entry response disclosed the marker')
                launch.assert_not_called()

                marker.write_bytes(b'real New download button selected\n')
                with self.assertRaises(RuntimeError) as stopped:
                    ADAPTER.dialog(['--entry'])
                self.assertTrue(stopped.exception is launch_error, 'Unexpected dialog launch refusal')
                args = ['/unused/real-zenity', '--entry', '--title=qualification:new-download:entry']
                if autonomous == '1':
                    launch.assert_called_once_with(args, stdin=None, stdout=subprocess.PIPE)
                else:
                    launch.assert_called_once_with(args, stdout=subprocess.PIPE)
                launch.reset_mock()

                for number in (errno.EACCES, errno.EIO):
                    with self.subTest(errno=number):
                        primary = OSError(number, 'private marker diagnosis', os.fspath(marker))
                        output = io.StringIO()
                        with (mock.patch.object(ADAPTER.os, 'stat', side_effect=primary) as probe,
                              redirect_stdout(output), self.assertRaises(OSError) as refused):
                            ADAPTER.dialog(['--entry'])
                        self.assertTrue(probe.call_count == 1 and probe.call_args.args == (marker,),
                                        'The marker probe was not reached as expected')
                        err = refused.exception
                        self.assertTrue(err.errno == number and err.__context__ is primary
                                        and err.__suppress_context__, 'The marker lost its original failure')
                        public = ''.join(traceback.format_exception(err))
                        self.assertTrue('Cannot inspect the new-download marker' in public
                                        and 'private marker diagnosis' not in public and str(marker) not in public,
                                        'Unexpected public marker refusal')
                        self.assertTrue(output.getvalue() == '', 'A refused entry supplied a scripted response')
                        launch.assert_not_called()

    def test_success_cannot_display_a_different_final_file(self):
        other = self.root / self.final.name
        other.write_bytes(b'other completed media')
        for path in (self.final.with_suffix('.missing'), other):
            with self.subTest(path=path), mock.patch.object(
                    ADAPTER.subprocess, 'Popen', side_effect=AssertionError('unexpected dialog launch')) as popen:
                args = self.success_args()
                args[-1] = '--text=The download is complete.\n\nFile: ' + str(path)
                with self.assertRaisesRegex(AssertionError, '^Completion dialog does not identify the verified final file$'):
                    ADAPTER.autonomous_dialog(args)
                popen.assert_not_called()

    def test_expected_wrapper_term_reaches_and_reaps_the_real_dialog_child(self):
        # A wrapper must not change the production single-Zenity-PID contract.
        # The live child acknowledges TERM and observes loss of its wrapper through its pipe.
        script = '''import importlib.util, os, pathlib, signal, subprocess, sys, time
spec = importlib.util.spec_from_file_location("adapter", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
root = pathlib.Path(sys.argv[2])
real_popen = subprocess.Popen
started = []
child_code = """import pathlib, select, signal, sys
root = pathlib.Path(sys.argv[1])
def received(number, _frame):
    (root / 'child-signal').write_text(str(number))
    sys.exit(128 + number)
signal.signal(signal.SIGTERM, received)
(root / 'child-ready').write_text('ready')
# The wrapper owns the pipe's only reader, including before pidfd admission.
owner = select.poll()
owner.register(sys.stdout.fileno(), select.POLLERR)
owner.poll()
sys.exit(70)
"""
def start(*_args, **_kwargs):
    process = real_popen([sys.executable, '-I', '-B', '-c', child_code, str(root)],
                         stdout=subprocess.PIPE)
    started.append(process)
    (root / 'child-pid').write_text(str(process.pid))
    return process
class Display:
    def wait_window(self, _title):
        deadline = time.monotonic() + 5
        while not (root / 'child-ready').exists():
            if time.monotonic() >= deadline:
                raise RuntimeError('child readiness timeout')
            time.sleep(.01)
        return 123
    def capture(self, _title, _record, *, expected_window=None):
        if expected_window != 123:
            raise RuntimeError('unbound first capture')
        return {'window':123, 'real_window':True}
    def close(self):
        pass
module.subprocess.Popen = start
module.Display = Display
status = module.autonomous_dialog(['--entry'])
dialog, = started
# Only this parent can distinguish its own reaped child from a live child or a zombie.
try:
    state = os.waitid(os.P_PID, dialog.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
except ChildProcessError:
    with (root / 'child-reaped').open('xb') as receipt:
        receipt.write(str(dialog.pid).encode('ascii'))
else:
    raise RuntimeError('dialog child still live at wrapper return' if state is None
                       else 'dialog child still waitable at wrapper return')
sys.exit(status)
'''
        def reap_wrapper():
            try:
                wrapper.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                wrapper.kill()
                wrapper.communicate(timeout=5)

        environment = dict(os.environ, FIXTURE_LABEL='signal-entry', FIXTURE_SCENARIO='signal-entry')
        wrapper = subprocess.Popen([sys.executable, '-I', '-B', '-c', script,
                                    str(PROJECT / 'tests/zenity-x11-events.py'), str(self.root)],
                                   env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        # unittest retains the original error and attempts each owned cleanup in LIFO order.
        self.addCleanup(reap_wrapper)
        self.addCleanup(wrapper.terminate)
        deadline = time.monotonic() + 5
        while True:
            self.assertIsNone(wrapper.poll(), 'adapter exited before its mapped-window witness')
            if self.record.exists() and any(row['event'] == 'window-mapped' for row in self.events()):
                break
            self.assertLess(time.monotonic(), deadline, 'adapter did not reach a mapped window')
            time.sleep(.01)
        child_pid = int((self.root / 'child-pid').read_text())
        handle = os.pidfd_open(child_pid)
        self.addCleanup(os.close, handle)
        wrapper.send_signal(signal.SIGTERM)
        stdout, stderr = wrapper.communicate(timeout=5)
        self.assertEqual(wrapper.returncode, 143, stderr.decode(errors='replace'))
        self.assertEqual(stdout, b'')
        self.assertEqual((self.root / 'child-signal').read_text(), str(int(signal.SIGTERM)))
        receipt = self.root / 'child-reaped'
        self.assertTrue(receipt.is_file(), 'wrapper returned without recording its reaped child')
        self.assertEqual(receipt.read_bytes(), str(child_pid).encode('ascii'), 'wrapper recorded a different child')
        observed = select.poll()
        observed.register(handle, select.POLLIN)
        self.assertTrue(any(flags & select.POLLIN for _, flags in observed.poll(0)), 'dialog child is still live')
        self.assertFalse(any(row['event'] == 'adapter-failed-before-rescue' for row in self.events()))


class EvidenceStreamTests(unittest.TestCase):
    def test_graphical_record_preserves_write_failure_and_closes_its_fd(self):
        for case in ('complete', 'open', 'short', 'write', 'close', 'short-close', 'write-close'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temporary:
                path = Path(temporary) / 'events.jsonl'
                existing = b'{"prior":true}\n'
                path.write_bytes(existing)
                primary = PermissionError(errno.EACCES, 'controlled refusal')
                secondary = OSError(errno.EIO, 'controlled close failure')
                phases = []
                descriptor = None
                released = False
                encoded = None

                def open_record(target, flags, mode):
                    nonlocal descriptor
                    phases.append('open')
                    self.assertEqual((target, flags, mode), (path, os.O_WRONLY | os.O_CREAT |
                                                            os.O_APPEND | os.O_NOFOLLOW, 0o600))
                    if case == 'open':
                        raise primary
                    descriptor = os.open(target, flags, mode)
                    return descriptor

                def write_record(fd, data):
                    nonlocal encoded
                    phases.append('write')
                    self.assertEqual(fd, descriptor)
                    encoded = data
                    if case.startswith('write'):
                        raise primary
                    return os.write(fd, data[:4] if case.startswith('short') else data)

                def close_record(fd):
                    nonlocal released
                    phases.append('close')
                    self.assertEqual(fd, descriptor)
                    os.close(fd)
                    released = True
                    if case.endswith('close'):
                        raise secondary

                fixture_os = SimpleNamespace(open=open_record, write=write_record, close=close_record,
                                             O_WRONLY=os.O_WRONLY, O_CREAT=os.O_CREAT,
                                             O_APPEND=os.O_APPEND, O_NOFOLLOW=os.O_NOFOLLOW)
                failure = None
                try:
                    with mock.patch.object(ADAPTER, 'os', fixture_os):
                        try:
                            ADAPTER.record_event(path, event='controlled')
                        except (OSError, RuntimeError) as error:
                            failure = error
                    self.assertEqual(phases, ['open'] if case == 'open' else ['open', 'write', 'close'])
                    if descriptor is not None:
                        with self.assertRaises(OSError) as closed:
                            os.fstat(descriptor)
                        self.assertEqual(closed.exception.errno, errno.EBADF)
                        self.assertIsNotNone(encoded)
                        row = json.loads(encoded)
                        self.assertEqual(row['event'], 'controlled')
                        self.assertIs(type(row['monotonic_ns']), int)
                        self.assertTrue(encoded.endswith(b'\n'))
                    if case == 'complete':
                        self.assertIsNone(failure)
                    elif case.startswith('short'):
                        self.assertIs(type(failure), RuntimeError)
                        self.assertEqual(str(failure), 'Incomplete graphical evidence record')
                    else:
                        self.assertIs(failure, secondary if case == 'close' else primary)
                    notes = getattr(failure, '__notes__', [])
                    self.assertEqual(notes, ['graphical evidence descriptor close also failed']
                                     if case in ('write-close', 'short-close') else [])
                    appended = (encoded if case in ('complete', 'close') else
                                encoded[:4] if case.startswith('short') else b'')
                    self.assertEqual(path.read_bytes(), existing + appended)
                finally:
                    if descriptor is not None and not released:
                        os.close(descriptor)

    def test_final_partial_failure_record_is_not_silently_discarded(self):
        with tempfile.TemporaryDirectory(prefix='zenity-stream-') as temporary:
            path = Path(temporary) / 'events.jsonl'
            first = event('window-mapped', 1, title='qualification:success:progress')
            last = event('adapter-failed-before-rescue', 2, title='qualification:success:progress')
            path.write_text(json.dumps(first) + '\n' + json.dumps(last))
            self.assertEqual(CHECK.read_events(path, 'success'), [first])
            with self.assertRaisesRegex(ValueError, '^Truncated final dialog evidence$'):
                CHECK.read_events(path, 'success', complete=True)
            with path.open('a') as stream:
                stream.write('\n')
            self.assertEqual(CHECK.read_events(path, 'success', complete=True), [first, last])

    def test_only_lf_commits_a_dialog_event(self):
        with tempfile.TemporaryDirectory(prefix='zenity-stream-') as temporary:
            path = Path(temporary) / 'events.jsonl'
            row = evidence()
            positive = [dict(item, label='success') for item in row['events']]
            failure = event('adapter-failed-before-rescue', 1_500_000_000, label='success')
            valid = b''.join(json.dumps(item).encode('utf-8') + b'\n' for item in positive)
            path.write_bytes(valid)
            row['events'] = CHECK.read_events(path, 'success', complete=True)
            self.assertEqual(row['events'], positive)
            CHECK.validate_scenario(row)
            for separator in (b'\n', b'\r\n', b'\r'):
                with self.subTest(separator=separator):
                    path.write_bytes(json.dumps(failure).encode('utf-8') + separator + valid)
                    if separator == b'\r':
                        for final in (False, True):
                            with self.assertRaises(json.JSONDecodeError) as caught:
                                CHECK.read_events(path, 'success', complete=final)
                            self.assertEqual(caught.exception.msg, 'Extra data')
                    else:
                        row['events'] = CHECK.read_events(path, 'success', complete=True)
                        self.assertEqual(row['events'], [failure, *positive])
                        with self.assertRaisesRegex(ValueError, '^Event adapter failed$'):
                            CHECK.validate_scenario(row)

    def test_only_missing_live_dialog_evidence_is_optional(self):
        with tempfile.TemporaryDirectory(prefix='zenity-stream-') as temporary:
            root = Path(temporary)
            path = root / 'events.jsonl'
            self.assertEqual(CHECK.read_events(path, 'success'), [])
            with self.assertRaises(FileNotFoundError) as missing:
                CHECK.read_events(path, 'success', complete=True)
            self.assertEqual(missing.exception.errno, errno.ENOENT)
            refusal = PermissionError(errno.EACCES, 'controlled inspection failure')
            with mock.patch.object(CHECK.os, 'open', side_effect=refusal) as attempted:
                with self.assertRaises(PermissionError) as failed:
                    CHECK.read_events(path, 'success')
            self.assertIs(failed.exception, refusal)
            attempted.assert_called_once()
            opened_path, flags = attempted.call_args.args
            self.assertEqual(Path(opened_path), path)
            self.assertTrue(flags & os.O_NOFOLLOW)
            self.assertTrue(flags & os.O_NONBLOCK)
            other = root / 'other.jsonl'
            path.symlink_to(other)
            for published in (False, True):
                with self.subTest(published=published):
                    if published:
                        other.write_bytes(b'{"label":"success"}\n')
                    with self.assertRaises(OSError) as linked:
                        CHECK.read_events(path, 'success', complete=True)
                    self.assertEqual(linked.exception.errno, errno.ELOOP)
            with self.assertRaisesRegex(ValueError, '^Dialog evidence must be a regular file$'):
                CHECK.read_events(Path(os.devnull), 'success')

    def test_dialog_title_and_explicit_label_must_agree(self):
        with tempfile.TemporaryDirectory(prefix='zenity-stream-') as temporary:
            path = Path(temporary) / 'events.jsonl'
            title_only = event('window-mapped', 1, title='qualification:success:progress')
            label_only = event('http-error-response', 2, label='error', status=404)
            agreement = event('progress-value', 3, label='success', title='qualification:success:progress', value=10)
            other = event('progress-value', 4, title='qualification:successor:progress', value=15)
            path.write_bytes(b''.join(json.dumps(item).encode('ascii') + b'\n'
                                      for item in (title_only, label_only, agreement, other)))
            self.assertEqual(CHECK.read_events(path, 'success', complete=True), [title_only, agreement])
            self.assertEqual(CHECK.read_events(path, 'error', complete=True), [label_only])
            self.assertEqual(CHECK.read_events(path, 'successor', complete=True), [other])
            with path.open('ab') as stream:
                stream.write(json.dumps(dict(agreement, label='error')).encode('ascii') + b'\n')
            for label in ('success', 'error'):
                for complete in (False, True):
                    with self.subTest(label=label, complete=complete):
                        with self.assertRaisesRegex(ValueError, '^Conflicting dialog event attribution$'):
                            CHECK.read_events(path, label, complete=complete)

    def test_partial_identity_is_never_evidence_for_another_invocation(self):
        with tempfile.TemporaryDirectory(prefix='zenity-stream-') as temporary:
            path = Path(temporary) / 'events.jsonl'
            chosen = event('dialog-result', 2, title='qualification:success:question')
            others = [event('dialog-result', 1, title='qualification:successor:question'),
                      event('dialog-result', 3, title='qualification:other:question')]
            path.write_text(''.join(json.dumps(row) + '\n' for row in [*others, chosen]))
            self.assertEqual(CHECK.read_events(path, 'success', complete=True), [chosen])


class MediaRouteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='zenity-media-route-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.content = b'0123456789abcdef'
        self.source = self.root / 'fixture-media'
        self.source.write_bytes(self.content)
        self.proof = self.root / 'predeclared-proof.json'
        self.events = self.root / 'events.jsonl'
        self.active = set()
        self.gate = mock.Mock()
        self.gate.wait.return_value = True
        routes = {
            '/registered.mp4': ('internal-label', self.source, self.gate, self.proof, False),
            '/error.mp4': ('controlled-error', self.source, self.gate, self.proof, True),
        }
        self.handler = CHECK.make_media_handler(routes, self.active, self.events)

    def request(self, target, headers=''):
        raw = f'GET {target} HTTP/1.0\r\nHost: fixture.invalid\r\n{headers}\r\n'.encode('ascii')

        class Request(self.handler):
            def setup(request):
                request.rfile = io.BytesIO(raw)
                request.wfile = io.BytesIO()

            def finish(request):
                pass

        request = Request(None, ('127.0.0.1', 12345), object())
        head, body = request.wfile.getvalue().split(b'\r\n\r\n', 1)
        return int(head.split(b' ', 2)[1]), head, body

    def test_decoded_content_requires_complete_rgb_frames_in_both_drivers(self):
        multi = load_module('multi_frame_witness', PROJECT / 'tests/multi-instance-real.py')
        first = bytes((64, 0, 0)) * (160 * 90)
        second = bytes((0, 64, 0)) * (160 * 90)
        for driver in (multi, CHECK):
            path = self.root / 'input.mp4'
            args = (path,) if driver is multi else (path, 'qualified-ffmpeg')
            command = (['ffmpeg', '-v', 'error'] if driver is multi else
                       ['qualified-ffmpeg', '-v', 'error', '-nostdin'])
            command += ['-i', str(path), '-map', '0:v:0', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-']
            keywords = {} if driver is multi else dict(timeout=20, stderr=subprocess.PIPE)
            failure = subprocess.CalledProcessError(17, 'controlled decoder')
            refusal = AssertionError if driver is multi else ValueError
            for name, output, message in (
                ('two-complete', first + second, None), ('one-complete', first, None),
                ('empty', b'', 'Media decoder returned no video frames'),
                ('partial-first', first[:-1], 'Media decoder returned an incomplete RGB frame'),
                ('partial-final', first + second[:3], 'Media decoder returned an incomplete RGB frame'),
                ('decoder-error', failure, None),
            ):
                with self.subTest(driver=driver.__name__, case=name):
                    def decode(actual, **options):
                        self.assertEqual(actual, command)
                        self.assertEqual(options, keywords)
                        if isinstance(output, BaseException):
                            raise output
                        return output

                    with mock.patch.object(driver.subprocess, 'check_output', side_effect=decode) as invoke:
                        if output is failure:
                            with self.assertRaises(subprocess.CalledProcessError) as caught:
                                driver.decoded_hash(*args)
                            self.assertIs(caught.exception, failure)
                        elif message:
                            with self.assertRaises(refusal) as caught:
                                driver.decoded_hash(*args)
                            self.assertIs(type(caught.exception), refusal)
                            self.assertEqual(str(caught.exception), message)
                        else:
                            self.assertEqual(driver.decoded_hash(*args), hashlib.sha256(output).hexdigest())
                    invoke.assert_called_once()

    def test_registered_media_and_range_use_the_preconstructed_record(self):
        # BaseHTTPRequestHandler reduces a leading // to / before dispatch.
        for target in ('/registered.mp4', '//registered.mp4'):
            with self.subTest(target=target):
                status, _, body = self.request(target)
                self.assertEqual((status, body), (200, self.content))
        status, head, body = self.request('/registered.mp4', 'Range: bytes=4-\r\n')
        self.assertEqual((status, body), (206, self.content[4:]))
        self.assertIn(b'Content-Range: bytes 4-15/16\r\n', head + b'\r\n')
        self.assertEqual(self.gate.wait.call_count, 3)
        self.assertEqual(self.active, set())
        self.assertFalse(self.events.exists())
        self.assertFalse(self.proof.exists())

    def test_unknown_alias_and_traversal_targets_cannot_access_media_or_evidence(self):
        targets = ('/unknown.mp4', '/nested/registered.mp4', '/x/../registered.mp4',
                   '/../registered.mp4', '/%2e%2e/registered.mp4', '/%72egistered.mp4',
                   '/registered.more.mp4', '/registered.mp4?query=ignored',
                   '/registered.mp4#ignored', 'http://fixture.invalid/registered.mp4',
                   '/REGISTERED.mp4', '/nested/error.mp4', '/error.mp4?query=ignored')
        for target in targets:
            with self.subTest(target=target), \
                    mock.patch.object(Path, 'read_bytes', side_effect=AssertionError('unregistered media read')), \
                    mock.patch.object(CHECK, 'write_json', side_effect=AssertionError('unregistered proof write')):
                status, _, _ = self.request(target)
                self.assertEqual(status, 404)
        self.gate.wait.assert_not_called()
        self.assertEqual(self.active, set())
        self.assertEqual({path.name for path in self.root.iterdir()}, {'fixture-media'})
        self.assertEqual(self.source.read_bytes(), self.content)

    def test_transfer_timeout_writes_only_the_preconstructed_failure_path(self):
        def timeout(_deadline):
            self.assertEqual(self.active, {'internal-label'})
            return False

        self.gate.wait.side_effect = timeout
        with mock.patch.object(CHECK, 'write_json', wraps=CHECK.write_json) as write:
            status, _, body = self.request('//registered.mp4')
        self.assertEqual(status, 200)
        self.assertEqual(body, self.content[:len(self.content) // 2])
        write.assert_called_once_with(self.proof, {'barrier_timeout': True})
        self.assertEqual(json.loads(self.proof.read_text()), {'barrier_timeout': True})
        self.assertEqual({path.name for path in self.root.iterdir()}, {'fixture-media', 'predeclared-proof.json'})
        self.assertEqual(self.active, set())

    def test_controlled_http_error_uses_the_registered_label_without_media_access(self):
        with mock.patch.object(Path, 'read_bytes', side_effect=AssertionError('error route read media')):
            status, _, _ = self.request('/error.mp4')
        self.assertEqual(status, 404)
        events = [json.loads(line) for line in self.events.read_text().splitlines()]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['event'], 'http-error-response')
        self.assertEqual(events[0]['label'], 'controlled-error')
        self.assertEqual(events[0]['status'], 404)
        self.assertGreater(events[0]['monotonic_ns'], 0)
        self.gate.wait.assert_not_called()
        self.assertFalse(self.proof.exists())


class WindowTitleTests(unittest.TestCase):
    @staticmethod
    def display(payload=b'output 100% $ \xc3\xa9', *, status=0, actual=2, fmt=8,
                length=None, remaining=0, null=False):
        display = ADAPTER.Display.__new__(ADAPTER.Display)
        display.display = object()
        display.x = mock.Mock()
        display.x.XInternAtom.side_effect = lambda _display, name, _only: 2 if name == b'UTF8_STRING' else 1
        primary = ctypes.create_string_buffer(payload)
        legacy = ctypes.create_string_buffer(b'output 100% $ \xe9')

        def property_read(*args):
            self_actual, self_fmt, self_length, self_remaining, self_value = args[7:]
            self_actual._obj.value = actual
            self_fmt._obj.value = fmt
            self_length._obj.value = len(payload) if length is None else length
            self_remaining._obj.value = remaining
            self_value._obj.value = None if null or not actual else ctypes.addressof(primary)
            return status

        def legacy_read(_display, _window, pointer):
            pointer._obj.value = ctypes.addressof(legacy)
            return 1

        display.x.XGetWindowProperty.side_effect = property_read
        display.x.XFetchName.side_effect = legacy_read
        return display

    def test_disappearing_window_requires_a_complete_fresh_inventory(self):
        for case in ('gone', 'still-present', 'foreign', 'sync-failure'):
            with self.subTest(case=case):
                display = self.display()
                display.display = 71
                display.errors = []
                display.confirmed_window_errors = 0
                next_serial = 10
                selected = []
                read = display.x.XGetWindowProperty.side_effect
                sync_failure = OSError(errno.EIO, 'injected sync failure')

                def property_read(*args):
                    nonlocal next_serial
                    window = args[1]
                    selected.append(window)
                    serial = next_serial
                    next_serial += 1
                    if window != 11:
                        return read(*args)
                    error = ADAPTER.XErrorEvent()
                    error.display, error.resourceid, error.serial = 71, 12 if case == 'foreign' else 11, serial
                    error.error_code, error.request_code = 3, 20
                    display.errors.append((71, error))
                    return 1

                def attributes(_display, _window, result):
                    nonlocal next_serial
                    next_serial += 1
                    result._obj.map_state = 2
                    return 1

                def sync(_display, _discard):
                    if case == 'sync-failure' and selected and selected[-1] == 11:
                        raise sync_failure

                display.x.XGetWindowProperty.side_effect = property_read
                display.x.XGetWindowAttributes.side_effect = attributes
                display.x.XNextRequest.side_effect = lambda _display: next_serial
                display.x.XSync.side_effect = sync
                fresh = (11,) if case == 'still-present' else (13,)
                display.root_children = mock.Mock(side_effect=[(7, 11), fresh])
                if case == 'gone':
                    self.assertEqual(display.mapped_windows(), [dict(window=13, title='output 100% $ é')])
                    self.assertEqual(selected, [7, 11, 13])
                    self.assertEqual(display.confirmed_window_errors, 1)
                else:
                    expected = ADAPTER.WindowChanged if case == 'still-present' else ADAPTER.WindowReadError
                    with self.assertRaises(expected) as observed:
                        display.mapped_windows()
                    self.assertEqual(str(observed.exception), 'Cannot read qualification window title')
                    if case == 'sync-failure':
                        self.assertIs(observed.exception.__cause__, sync_failure)
                    self.assertEqual(selected, [7, 11])
                    self.assertEqual(display.confirmed_window_errors, 0)
                self.assertEqual(display.root_children.call_count, 2 if case in ('gone', 'still-present') else 1)
                self.assertEqual(len(display.errors), 1)

    def test_multi_dialog_correlates_repeated_titles_and_preserves_missing_results(self):
        title = 'qualification:cycle0-C:question'
        with tempfile.TemporaryDirectory() as directory:
            record = Path(directory) / 'events.jsonl'
            env = dict(FIXTURE_AUTONOMOUS='0', FIXTURE_LABEL='cycle0-C',
                       FIXTURE_REAL_ZENITY='/fixture/zenity', FIXTURE_X11_EVENTS=str(record))
            for phase in ('window-lookup', 'action-send', 'action-sync', 'response-wait', None):
                child = mock.create_autospec(subprocess.Popen, instance=True)
                child.returncode = 1
                child.communicate.return_value = (b'', None)
                child.poll.return_value = 1
                child.stdout = io.BytesIO()
                display = ADAPTER.Display.__new__(ADAPTER.Display)
                display.display = 11
                display.x = mock.Mock(spec_set=['XInternAtom', 'XSendEvent', 'XFlush'])
                display.x.XInternAtom.return_value = 5
                display.x.XSendEvent.return_value = 1
                display.wait_window = mock.Mock(return_value=17)
                display.synchronize = mock.Mock()
                display.close = mock.Mock()
                primary = RuntimeError('private injected diagnostic')
                if phase == 'window-lookup':
                    display.wait_window.side_effect = primary
                elif phase == 'action-send':
                    display.x.XSendEvent.side_effect = primary
                elif phase == 'action-sync':
                    display.synchronize.side_effect = primary
                elif phase == 'response-wait':
                    child.communicate.side_effect = primary
                with (mock.patch.dict(os.environ, env),
                      mock.patch.object(ADAPTER, 'Display', return_value=display),
                      mock.patch.object(ADAPTER.subprocess, 'Popen', return_value=child),
                      mock.patch.object(sys, 'stdout', SimpleNamespace(buffer=io.BytesIO()))):
                    if phase is None:
                        self.assertEqual(ADAPTER.dialog(['--question']), 1)
                    else:
                        with self.assertRaises(RuntimeError) as caught:
                            ADAPTER.dialog(['--question'])
                        self.assertIs(caught.exception, primary)
                display.close.assert_called_once_with()
            content = record.read_text()
            self.assertNotIn('private injected diagnostic', content)
            events = [json.loads(line) for line in content.splitlines()]
            starts = [row for row in events if row['event'] == 'dialog-request']
            self.assertEqual(len(starts), 5)
            ids = [row['invocation'] for row in starts]
            self.assertEqual(len(set(ids)), 5)
            self.assertTrue(all(re.fullmatch(r'[0-9a-f]{32}', value) for value in ids))
            for identifier, phase in zip(ids, ('window-lookup', 'action-send', 'action-sync', 'response-wait', None)):
                rows = [row for row in events if row['invocation'] == identifier]
                kinds = [row['event'] for row in rows]
                expected = ['dialog-request']
                if phase != 'window-lookup':
                    expected.append('input-action')
                if phase in ('response-wait', None):
                    expected.append('dialog-action-complete')
                expected.append('dialog-result' if phase is None else 'adapter-failed-before-rescue')
                if phase is None:
                    expected.append('adapter-completed')
                self.assertEqual(kinds, expected)
                self.assertTrue(all(row['title'] == title for row in rows))
                if phase is not None:
                    self.assertEqual(rows[-1]['phase'], phase)
                else:
                    self.assertEqual(rows[-2]['status'], 1)
                for row in rows:
                    if row['event'] in ('input-action', 'dialog-action-complete'):
                        self.assertEqual(row['window'], 17)

    def test_multi_dialog_retains_primary_reaps_owned_child_and_closes_stdout(self):
        for mode in ('action', 'poll', 'display-only'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                record = Path(directory) / 'events.jsonl'
                env = dict(FIXTURE_AUTONOMOUS='0', FIXTURE_LABEL='cycle0-C',
                           FIXTURE_REAL_ZENITY='/fixture/zenity', FIXTURE_X11_EVENTS=str(record))
                child = mock.create_autospec(subprocess.Popen, instance=True)
                child.stdout = mock.Mock(spec_set=['close', 'closed'])
                child.stdout.closed = False
                child.returncode = 1
                child.communicate.return_value = (b'', None)
                display = mock.create_autospec(ADAPTER.Display, instance=True, spec_set=True)
                primary = RuntimeError('private-action')
                close_error = OSError('private-display-close')
                display.close.side_effect = close_error

                def action(title, choice, path, *, invocation, extra_buttons):
                    self.assertEqual((title, choice, path, extra_buttons),
                                     ('qualification:cycle0-C:question', 'window-close', str(record), 0))
                    if mode == 'action':
                        invocation['phase'] = 'window-lookup'
                        raise primary
                    ADAPTER.record_event(path, event='input-action', title=title, invocation=invocation['id'],
                                         action=choice, window=17, real_window=True, human_gesture=False)
                    return 17

                display.action.side_effect = action
                expected = ['display-close']
                if mode == 'display-only':
                    child.poll.return_value = 1
                    child.stdout.closed = True
                else:
                    if mode == 'poll':
                        child.poll.side_effect = OSError('private-poll')
                        expected.append('child-poll')
                    else:
                        child.poll.return_value = None
                        child.terminate.side_effect = PermissionError('private-terminate')
                        expected.append('child-terminate')
                    child.wait.side_effect = [subprocess.TimeoutExpired(['private'], 10),
                                              OSError('private-final-wait')]
                    child.kill.side_effect = PermissionError('private-kill')
                    child.stdout.close.side_effect = OSError('private-stdout')
                    expected.extend(['child-wait', 'child-kill', 'child-final-wait', 'stdout-close'])
                with (mock.patch.dict(os.environ, env),
                      mock.patch.object(ADAPTER, 'Display', return_value=display),
                      mock.patch.object(ADAPTER.subprocess, 'Popen', return_value=child),
                      mock.patch.object(sys, 'stdout', SimpleNamespace(buffer=io.BytesIO()))):
                    with self.assertRaises((RuntimeError, OSError)) as caught:
                        ADAPTER.dialog(['--question'])
                self.assertIs(caught.exception, primary if mode == 'action' else close_error)
                notes = expected if mode == 'action' else expected[1:]
                self.assertEqual(getattr(caught.exception, '__notes__', []),
                                 ['Secondary graphical adapter cleanup failure during ' + phase for phase in notes])
                display.close.assert_called_once_with()
                child.poll.assert_called_once_with()
                if mode == 'display-only':
                    child.wait.assert_not_called()
                    child.kill.assert_not_called()
                    child.stdout.close.assert_not_called()
                else:
                    self.assertEqual(child.wait.call_args_list, [mock.call(timeout=10)] * 2)
                    child.kill.assert_called_once_with()
                    child.stdout.close.assert_called_once_with()
                if mode == 'action':
                    child.terminate.assert_called_once_with()
                else:
                    child.terminate.assert_not_called()
                content = record.read_text()
                self.assertNotIn('private-', content)
                rows = [json.loads(line) for line in content.splitlines()]
                ids = {row['invocation'] for row in rows}
                self.assertEqual(len(ids), 1)
                self.assertEqual(rows[-1]['event'], 'adapter-cleanup-failed')
                self.assertEqual(rows[-1]['phases'], expected)
                if mode == 'action':
                    self.assertEqual(rows[-2]['event'], 'adapter-failed-before-rescue')
                    self.assertEqual(rows[-2]['phase'], 'window-lookup')
                    self.assertFalse(any(row['event'] == 'dialog-result' for row in rows))
                else:
                    self.assertEqual((rows[-2]['event'], rows[-2]['status']), ('dialog-result', 1))

    def test_multi_dialog_acknowledges_clean_resources_before_return(self):
        for fault in (False, True):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                record = Path(directory) / 'events.jsonl'
                env = dict(FIXTURE_AUTONOMOUS='0', FIXTURE_LABEL='entry-window-close',
                           FIXTURE_REAL_ZENITY='/fixture/zenity', FIXTURE_X11_EVENTS=str(record))
                child = mock.create_autospec(subprocess.Popen, instance=True)
                child.returncode = 1
                child.stdout = io.BytesIO()
                child.communicate.return_value = (b'', None)
                child.poll.return_value = 1
                display = mock.create_autospec(ADAPTER.Display, instance=True, spec_set=True)
                close_error = OSError('private display')
                if fault:
                    display.close.side_effect = close_error
                original = ADAPTER.record_event

                def emit(path, **row):
                    if row['event'] == 'adapter-completed':
                        self.assertTrue(child.stdout.closed)
                        display.close.assert_called_once_with()
                        child.poll.assert_called_once_with()
                    if fault and row['event'] == 'adapter-cleanup-failed':
                        raise OSError('private evidence')
                    original(path, **row)

                def action(title, choice, path, *, invocation, extra_buttons):
                    original(path, event='input-action', title=title, action=choice, window=3,
                             real_window=True, human_gesture=False, invocation=invocation['id'])
                    return 3

                display.action.side_effect = action
                with (mock.patch.dict(os.environ, env),
                      mock.patch.object(ADAPTER, 'Display', return_value=display),
                      mock.patch.object(ADAPTER.subprocess, 'Popen', return_value=child),
                      mock.patch.object(ADAPTER, 'record_event', side_effect=emit),
                      mock.patch.object(sys, 'stdout', SimpleNamespace(buffer=io.BytesIO()))):
                    if fault:
                        with self.assertRaises(OSError) as caught:
                            ADAPTER.dialog(['--entry'])
                        self.assertIs(caught.exception, close_error)
                        self.assertEqual(caught.exception.__notes__,
                                         ['Could not record the private graphical adapter cleanup failure'])
                    else:
                        self.assertEqual(ADAPTER.dialog(['--entry']), 1)
                records = [json.loads(line) for line in record.read_text().splitlines()]
                self.assertEqual(records[-1]['event'], 'dialog-result' if fault else 'adapter-completed')
                self.assertEqual(len({row['invocation'] for row in records}), 1)
                driver = load_module('multi_native_verdict', PROJECT / 'tests/multi-instance-real.py')
                keyboard = dict(event='keyboard-readiness-before-dialogs',
                                title='qualification:keyboard-readiness', window=2, attempts=2,
                                completed_pairs=2, monotonic_ns=1)
                if fault:
                    with self.assertRaisesRegex(AssertionError, 'native dialog acknowledgement missing'):
                        driver.validate_native_dialogs([keyboard, *records], {'entry-window-close'})
                else:
                    driver.validate_native_dialogs([keyboard, *records], {'entry-window-close'})

    def test_multi_progress_gestures_keep_the_observed_window(self):
        driver = load_module('multi_progress', PROJECT / 'tests/multi-instance-real.py')
        session = ADAPTER.Session.__new__(ADAPTER.Session)
        session.env = {'FIXTURE_X11_EVENTS': 'events'}
        for label, action in (('cycle0-A', 'window-close'), ('cycle1-A', 'cancel')):
            with self.subTest(label=label):
                title = f'qualification:{label}:progress'
                session.display = mock.create_autospec(ADAPTER.Display, instance=True)
                session.display.wait_window.return_value = 17
                driver.request_progress_closure(session, label)
                self.assertEqual(session.display.method_calls, [
                    mock.call.wait_window(title),
                    mock.call.action(title, action, 'events', expected_window=17),
                ])

    def test_multi_progress_rejects_replaced_window_before_input(self):
        driver = load_module('multi_replaced', PROJECT / 'tests/multi-instance-real.py')
        session = ADAPTER.Session.__new__(ADAPTER.Session)
        session.env = {'FIXTURE_X11_EVENTS': 'events'}
        session.display = self.display()
        title = 'qualification:cycle0-A:progress'
        session.display.mapped_windows = mock.Mock(side_effect=[
            [dict(title=title, window=17)], [dict(title=title, window=18)]])
        with mock.patch.object(ADAPTER, 'record_event') as record:
            with self.assertRaisesRegex(AssertionError, 'progress window changed'):
                driver.request_progress_closure(session, 'cycle0-A')
            record.assert_not_called()
        session.display.x.XSendEvent.assert_not_called()

    def test_multi_native_dialog_verdict_refuses_missing_or_crossed_records(self):
        driver = load_module('multi_native_dialogs', PROJECT / 'tests/multi-instance-real.py')
        self.assertTrue(hasattr(driver, 'validate_native_dialogs'), 'native dialog acknowledgement consumer missing')
        token = 'a' * 32
        title = 'qualification:cycle0-A:info'
        action = dict(action='window-close')
        common = dict(invocation=token, title=title)
        keyboard = dict(event='keyboard-readiness-before-dialogs', title='qualification:keyboard-readiness',
                        window=9, attempts=3, completed_pairs=2, monotonic_ns=1)
        progress = dict(event='dialog-exec-request', title='qualification:cycle0-A:progress', invocation='b' * 32,
                        monotonic_ns=2)
        gesture = dict(event='input-action', title=progress['title'], **action, real_window=True,
                       window=17, human_gesture=False, monotonic_ns=3)
        stream = [keyboard, progress, gesture, dict(event='dialog-request', monotonic_ns=4, **common, **action),
                  dict(event='input-action', monotonic_ns=5, **common, **action, window=11,
                       real_window=True, human_gesture=False),
                  dict(event='dialog-action-complete', monotonic_ns=6, **common, **action, window=11),
                  dict(event='dialog-result', monotonic_ns=7, **common, status=1, selected_new_download=False),
                  dict(event='adapter-completed', monotonic_ns=8, **common)]
        driver.validate_native_dialogs(stream, {'cycle0-A'})
        cases = [(stream[:3], 'expected native dialog request missing'),
                 (stream[:-1], 'native dialog acknowledgement missing'),
                 (stream + [stream[-1]], 'native dialog event sequence'),
                 ([*stream[:1], *stream[2:]], 'expected native progress request'),
                 ([*stream[:2], *stream[3:]], 'native progress gesture missing'),
                 (stream + [dict(stream[-1], invocation=progress['invocation'], title=progress['title'])],
                  'unexpected native dialog'),
                 ([*stream[:4], dict(stream[4], invocation='c' * 32), *stream[5:]], 'native dialog event sequence'),
                 ([*stream[:5], dict(stream[5], window=12), *stream[6:]], 'native action target'),
                 ([*stream[:6], dict(stream[6], status=0), stream[7]], 'native dialog response'),
                 ([*stream[:6], dict(stream[6], status=True), stream[7]], 'native dialog response'),
                 ([*stream[:5], dict(stream[5], monotonic_ns=2), *stream[6:]], 'native dialog event sequence'),
                 (stream + [dict(stream[-1], event='adapter-cleanup-failed', phases=['stdout-close'])],
                  'native adapter reported a failure')]
        for rows, expected in cases:
            with self.subTest(reason=expected), self.assertRaisesRegex(AssertionError, expected):
                driver.validate_native_dialogs(rows, {'cycle0-A'})
        driver.validate_native_dialogs([keyboard], {'stopping-owner'})
        driver.validate_native_dialogs([keyboard, dict(progress, title='qualification:stopping-owner:progress')],
                                       {'stopping-owner'})

    def test_utf8_accent_is_exact_and_absent_property_uses_legacy(self):
        current = self.display()
        self.assertEqual(current.window_title(123), 'output 100% $ é')
        current.x.XFetchName.assert_not_called()
        current.x.XFree.assert_called_once()
        legacy = self.display(actual=0, length=0)
        self.assertEqual(legacy.window_title(123), 'output 100% $ é')
        legacy.x.XFetchName.assert_called_once()

    def test_refused_truncated_and_malformed_properties_cannot_fall_back(self):
        for change in ({'status': 1}, {'actual': 3}, {'fmt': 16}, {'length': 8193},
                       {'remaining': 1}, {'null': True}, {'payload': b'\xff'}):
            with self.subTest(change=change):
                display = self.display(**change)
                with self.assertRaises((RuntimeError, UnicodeDecodeError)):
                    display.window_title(123)
                display.x.XFetchName.assert_not_called()


class LocaleProtocolTests(unittest.TestCase):
    def test_gui_utf8_boundary_preserves_host_and_non_character_categories(self):
        source = (PROJECT / 'src/download-video-gui.sh').read_text(encoding='utf-8')
        self.assertEqual(source.count('\nmain "$@"'), 1)
        source = source.rsplit('\nmain "$@"', 1)[0]
        categories = ('LC_ALL', 'LC_CTYPE', 'LANG', 'LANGUAGE', 'LC_MESSAGES',
                      'LC_NUMERIC', 'LC_COLLATE', 'LC_TIME', 'LC_MONETARY',
                      'LC_ADDRESS', 'LC_IDENTIFICATION', 'LC_MEASUREMENT',
                      'LC_NAME', 'LC_PAPER', 'LC_TELEPHONE')
        probe = 'for category in ' + ' '.join(categories) + '; do\n'
        probe += '    printf "%s\\0" "${!category-}"\ndone\n'
        cases = (
            ('preserved', 'fr_FR.utf8', {'fr_FR.utf8': 'UTF-8'}, [], 0, None),
            ('neutral', 'C', {'C': 'ANSI_X3.4-1968', 'C.UTF-8': 'UTF-8'}, [], 0, 'C.UTF-8'),
            ('alias', 'C', {'C': 'ANSI_X3.4-1968', 'C.utf8': 'UTF-8'}, [], 0, 'C.utf8'),
            ('candidate-diagnostic', 'C', {'C': 'ANSI_X3.4-1968', 'C.UTF-8': 'UTF-8\nwarning',
                                         'C.utf8': 'UTF-8'}, [], 0, 'C.utf8'),
            ('fallback', 'C', {'C': 'ANSI_X3.4-1968', 'fr_FR.utf8': 'UTF-8'},
             ['C', 'fr_FR.utf8'], 0, 'fr_FR.utf8'),
            ('category-only', '', {'': 'ANSI_X3.4-1968', 'C.UTF-8': 'UTF-8'}, [], 0, 'C.UTF-8'),
            ('unavailable', 'C', {'C': 'ANSI_X3.4-1968'}, ['C'], 69, None),
            ('list-error', 'C', {'C': 'ANSI_X3.4-1968'}, None, 69, None),
            ('probe-error', 'C', {}, [], 69, None),
            ('nul', 'C', {'C': ['UTF-\x008\n', '', 0], 'C.UTF-8': 'UTF8'}, [], 69, None),
            ('extra-lf', 'C', {'C': ['UTF-8\n\n', '', 0], 'C.UTF-8': 'UTF8'}, [], 69, None),
            ('missing-lf', 'C', {'C': ['UTF-8', '', 0], 'C.UTF-8': 'UTF8'}, [], 69, None),
            ('producer-error', 'C', {'C': ['UTF-8\n', '', 23], 'C.UTF-8': 'UTF8'}, [], 69, None),
            ('stderr-only', 'C', {'C': ['', 'UTF-8\n', 0], 'C.UTF-8': 'UTF8'}, [], 69, None),
            ('mixed-streams', 'C', {'C': ['UTF-8\n', '\x00', 0], 'C.UTF-8': 'UTF8'}, [], 69, None),
            ('candidate-missing-lf', 'C', {'C': 'ANSI_X3.4-1968', 'C.UTF-8': ['UTF-8', '', 0],
                                           'C.utf8': 'UTF-8'}, [], 0, 'C.utf8'),
            ('candidate-nul', 'C', {'C': 'ANSI_X3.4-1968', 'C.UTF-8': ['UTF-\x008\n', '', 0],
                                    'C.utf8': 'UTF8'}, [], 0, 'C.utf8'),
            ('candidate-lf', 'C', {'C': 'ANSI_X3.4-1968', 'C.UTF-8': ['UTF-8\n\n', '', 0],
                                   'C.utf8': 'UTF-8'}, [], 0, 'C.utf8'),
            ('invalid-category', 'project_missing_LOCALE.utf8', {'project_missing_LOCALE.utf8': 'ANSI_X3.4-1968'}, [], 69, None),
        )
        with tempfile.TemporaryDirectory(prefix='zenity-locale-boundary-') as temporary:
            root = Path(temporary)
            binary = root / 'bin'
            binary.mkdir(mode=0o700)
            locale = binary / 'locale'
            locale.write_text('#!/usr/bin/python3\n'
                              'import json, os, sys\n'
                              'from pathlib import Path\n'
                              'policy = json.loads(Path(os.environ["LOCALE_TEST_POLICY"]).read_bytes())\n'
                              'if sys.argv[1:] == ["-a"]:\n'
                              '    if policy["available"] is None: sys.exit(7)\n'
                              '    print("\\n".join(policy["available"]))\n'
                              'elif sys.argv[1:] == ["charmap"]:\n'
                              '    value = policy["charmaps"].get(os.environ.get("LC_ALL", ""))\n'
                              '    if value is None: sys.exit(1)\n'
                              '    if isinstance(value, list):\n'
                              '        raw, warning, code = value\n'
                              '        sys.stdout.buffer.write(raw.encode("ascii"))\n'
                              '        sys.stdout.flush()\n'
                              '        sys.stderr.buffer.write(warning.encode("ascii"))\n'
                              '        sys.stderr.flush()\n'
                              '        with open(os.environ["LOCALE_TEST_RECORD"], "ab") as trace:\n'
                              '            trace.write(json.dumps(value).encode("ascii"))\n'
                              '        sys.exit(code)\n'
                              '    if os.environ.get("LC_ALL") == "project_missing_LOCALE.utf8": print("invalid locale", file=sys.stderr)\n'
                              '    print(value)\n'
                              'else: sys.exit(2)\n', encoding='utf-8')
            locale.chmod(0o700)
            zenity = binary / 'zenity'
            zenity.write_text('#!/bin/bash\n' + probe + 'printf "%s\\0" "$@"\nexit 42\n', encoding='utf-8')
            zenity.chmod(0o700)
            policy = root / 'policy.json'
            for label, inherited_all, charmaps, available, expected, selected in cases:
                with self.subTest(case=label):
                    policy.write_text(json.dumps(dict(charmaps=charmaps, available=available)), encoding='utf-8')
                    record = root / (label + '.record')
                    environment = dict(os.environ, PATH=str(binary) + os.pathsep + os.environ['PATH'],
                                       LOCALE_TEST_RECORD=str(record), LOCALE_TEST_POLICY=str(policy), LC_ALL=inherited_all, LC_CTYPE='C',
                                       LANG='fr_FR.utf8', LANGUAGE='fr_FR:fr')
                    for category in categories[4:]:
                        environment[category] = 'fr_FR.utf8'
                    statements = ('\n' + probe + 'initialize_zenity_command || exit $?\n'
                                  + probe + 'set +e\n"${ZENITY_COMMAND[@]}" --text="été 日本語"\n'
                                  + 'status=$?\n' + probe + 'exit "$status"\n')
                    completed = subprocess.run(['bash', '-s'], input=(source + statements).encode('utf-8'),
                                               env=environment, capture_output=True, timeout=10)
                    for value in charmaps.values():
                        if isinstance(value, list):
                            self.assertEqual(json.loads(record.read_bytes()), value)
                    self.assertEqual(completed.returncode, 42 if expected == 0 else expected, completed.stderr)
                    fields = completed.stdout.split(b'\0')
                    parent = [environment[name].encode('utf-8') for name in categories]
                    self.assertEqual(fields[:len(categories)], parent)
                    if expected:
                        self.assertEqual(len(fields), len(categories) + 1)
                        if isinstance(charmaps.get(inherited_all), list):
                            self.assertEqual(completed.stderr, b'Error: unable to inspect the character encoding for Zenity.\n')
                        else:
                            self.assertIn(b'Error:', completed.stderr)
                        continue
                    self.assertEqual(fields[len(categories):2 * len(categories)], parent)
                    child = dict(zip(categories, fields[2 * len(categories):3 * len(categories)]))
                    self.assertEqual(child['LANGUAGE'], b'fr_FR:fr')
                    self.assertEqual(child['LANG'], b'fr_FR.utf8')
                    if selected is None:
                        self.assertEqual(list(child.values()), parent)
                    else:
                        self.assertEqual(child['LC_ALL'], b'')
                        self.assertEqual(child['LC_CTYPE'], selected.encode('ascii'))
                        for category in categories[4:]:
                            self.assertEqual(child[category], (inherited_all or 'fr_FR.utf8').encode('ascii'))
                    self.assertEqual(fields[3 * len(categories)], '--text=été 日本語'.encode('utf-8'))
                    self.assertEqual(fields[3 * len(categories) + 1:-1], parent)

    def run_gui_locale_callsite(self, source, target):
        categories = ('LC_ALL', 'LC_CTYPE', 'LANG', 'LANGUAGE', 'LC_MESSAGES',
                      'LC_NUMERIC', 'LC_COLLATE', 'LC_TIME', 'LC_MONETARY')
        probe = 'for category in ' + ' '.join(categories) + '; do\n'
        probe += '    printf "%s\\0" "${!category-}"\ndone\n'
        overrides = tuple(f'{prefix}_{response}' for prefix in ('ZENITY', 'DIALOG')
                          for response in ('OK', 'CANCEL', 'ESC', 'ERROR', 'TIMEOUT', 'EXTRA'))
        # Even an empty override can change a dialog's return code.
        probe += 'for response in ' + ' '.join(overrides) + '; do\n'
        probe += '    printf "%s\\0" "${!response-unset}"\ndone\n'
        self.assertEqual(source.count('\nmain "$@"'), 1)
        source = source.rsplit('\nmain "$@"', 1)[0]
        source += '\n' + (PROJECT / 'src/private-process-signals.sh').read_text(encoding='utf-8')
        with tempfile.TemporaryDirectory(prefix='zenity-locale-callsite-') as temporary:
            root = Path(temporary)
            binary = root / 'bin'
            binary.mkdir(mode=0o700)
            if target == 'progress':
                os.mkfifo(root / 'input', 0o600)
            else:
                (root / 'input').write_bytes(b'')
            # Construct filesystem bytes explicitly even under native ASCII Python.
            initial = os.fsencode(root) + '/préselection 日本語'.encode('utf-8')
            destination = os.fsencode(root) + '/destination été 日本語'.encode('utf-8')
            os.mkdir(initial)
            os.mkdir(destination)
            locale = binary / 'locale'
            locale.write_text('#!/bin/bash\n'
                              'if [[ ${1-} == charmap && ${LC_ALL-} == C.UTF-8 ]]; then\n'
                              '    printf "UTF-8\\n"\n'
                              'elif [[ ${1-} == charmap && ${LC_ALL-} == C ]]; then\n'
                              '    printf "ANSI_X3.4-1968\\n"\n'
                              'else exit 1; fi\n', encoding='utf-8')
            locale.chmod(0o700)
            zenity = binary / 'zenity'
            zenity.write_text('#!/bin/bash\n{\n' + probe + '} >"${LOCALE_TEST_ROOT}/child.env"\n'
                              'printf "%s\\0" "$@" >"${LOCALE_TEST_ROOT}/child.argv"\n'
                              'printf "%s\\n" "$$" >"${LOCALE_TEST_ROOT}/child.pid"\n'
                              'if [[ ${1-} == --file-selection ]]; then\n'
                              '    printf "%s\\n" "$LOCALE_TEST_DESTINATION"\n    exit 0\nfi\n'
                              'exit 1\n', encoding='utf-8')
            zenity.chmod(0o700)
            environment = dict(os.environ, PATH=str(binary) + os.pathsep + os.environ['PATH'],
                               LOCALE_TEST_ROOT=str(root), LOCALE_TEST_TARGET=target,
                               LOCALE_TEST_INITIAL=os.fsdecode(initial),
                               LOCALE_TEST_DESTINATION=os.fsdecode(destination),
                               LC_ALL='C', LC_CTYPE='C', LANG='fr_FR.utf8', LANGUAGE='fr_FR:fr',
                               LC_MESSAGES='fr_FR.utf8', LC_NUMERIC='fr_FR.utf8',
                               LC_COLLATE='fr_FR.utf8', LC_TIME='fr_FR.utf8', LC_MONETARY='fr_FR.utf8')
            environment.update(dict.fromkeys(overrides, '0'))
            # Actual main and startup run until script resolution, where the
            # fixture enters the real launch function without a media session.
            # Registered children are waited, and only fixture-owned files exist.
            statements = r'''
cleanup() { :; }
begin_signal_registration() { :; }
finish_signal_registration() {
    # Directory registration and removal have no child. Record every
    # actual registration so a missing or duplicate launch fails.
    [[ -n ${ZENITY_PID} ]] || return 0
    printf '%s\n' "${ZENITY_PID}" >>"${LOCALE_TEST_ROOT}/registered.pid"
    if [[ ${LOCALE_TEST_TARGET} != capture ]]; then
        set +e
        wait "${ZENITY_PID}"
        printf '%s\n' "$?" >"${LOCALE_TEST_ROOT}/status"
        if [[ ${LOCALE_TEST_TARGET} == progress ]]; then
            [[ -n ${PROGRESS_MONITOR_PID} ]] || exit 93
            wait "${PROGRESS_MONITOR_PID}"
            [[ $? == 42 ]] || exit 94
        fi
        exit 0
    fi
}
bash() {
    # A distinct status proves that the monitor was called and collected.
    [[ $# == 6 && $1 == /dev/null && $4 == "${RESULT_FILE}" && $5 == video ]] || return 95
    return 42
}
run_fixture() {
    # Later diagnostics must also stay private when other programs run.
    [[ ${ZENITY_ERROR@a} != *x* ]] || exit 92
    RUNTIME_TMPDIR=${LOCALE_TEST_ROOT}
    PROGRESS_PIPE=${LOCALE_TEST_ROOT}/input
    PROGRESS_DIALOG_ERROR_FILE=${LOCALE_TEST_ROOT}/dialog-error
    PROGRESS_MONITOR_ERROR_FILE=${LOCALE_TEST_ROOT}/monitor-error
    PROGRESS_MONITOR=/dev/null
    RESULT_FILE=${LOCALE_TEST_ROOT}/result
    PROGRESS_PROFILE=video
    OUTPUT_DIR=${LOCALE_TEST_ROOT}
    case ${LOCALE_TEST_TARGET} in
        capture)
            captured=''
            select_output_dir captured "${LOCALE_TEST_INITIAL}"
            printf '%s\n' "${ZENITY_STATUS}" >"${LOCALE_TEST_ROOT}/status"
            printf '%s' "${captured}" >"${LOCALE_TEST_ROOT}/captured"
            exit 0
            ;;
        arte) wait_for_arte_catalogue ;;
        progress) run_progress_dialog ;;
    esac
    exit 97
}
resolve_script_dir() {
'''
            statements += '{\n' + probe + '} >"${LOCALE_TEST_ROOT}/parent-after.env"\nrun_fixture\n}\n'
            # A removed startup call must fail the same oracle, not accidentally
            # continue to the real user's request-selection implementation.
            statements += 'collect_download_request() { run_fixture; }\n'
            statements += '{\n' + probe + '} >"${LOCALE_TEST_ROOT}/parent-before.env"\nmain\n'
            completed = subprocess.run(['/bin/bash', '-s'], input=(source + statements).encode('utf-8'),
                                       env=environment, capture_output=True, timeout=10)
            self.assertEqual((completed.returncode, completed.stderr), (0, b''))
            self.assertEqual((root / 'status').read_bytes(), b'0\n' if target == 'capture' else b'1\n')
            registered = (root / 'registered.pid').read_bytes()
            self.assertRegex(registered, rb'\A[1-9][0-9]*\n\Z')
            self.assertEqual(registered, (root / 'child.pid').read_bytes())
            # The GUI reuses ZENITY_ERROR for the current dialog's diagnostic.
            parent = [environment[name].encode('utf-8') for name in categories]
            parent.extend(b'' if name == 'ZENITY_ERROR' else b'0' for name in overrides)
            self.assertEqual((root / 'parent-before.env').read_bytes().split(b'\0')[:-1], parent)
            self.assertEqual((root / 'parent-after.env').read_bytes().split(b'\0')[:-1], parent)
            child_values = (root / 'child.env').read_bytes().split(b'\0')[:-1]
            self.assertEqual(child_values[len(categories):], [b'unset'] * len(overrides))
            child = dict(zip(categories, child_values[:len(categories)], strict=True))
            self.assertEqual(child['LC_ALL'], b'', 'Zenity launch bypassed the UTF-8 boundary')
            self.assertEqual(child['LC_CTYPE'], b'C.UTF-8', 'Zenity launch bypassed the UTF-8 boundary')
            self.assertEqual(child['LANG'], b'fr_FR.utf8')
            self.assertEqual(child['LANGUAGE'], b'fr_FR:fr')
            for category in categories[4:]:
                self.assertEqual(child[category], b'C')
            arguments = (root / 'child.argv').read_bytes().split(b'\0')[:-1]
            if target == 'capture':
                self.assertIn(b'--file-selection', arguments)
                self.assertIn(b'--directory', arguments)
                self.assertIn(b'--filename=' + initial + b'/', arguments)
                self.assertEqual((root / 'captured').read_bytes(), os.path.realpath(destination))
            else:
                self.assertIn(b'--progress', arguments)
                self.assertEqual(b'--pulsate' in arguments, target == 'arte')

    def test_gui_utf8_boundary_is_wired_to_startup_and_all_three_launch_sites(self):
        source = (PROJECT / 'src/download-video-gui.sh').read_text(encoding='utf-8')
        for target in ('capture', 'arte', 'progress'):
            with self.subTest(target=target):
                self.run_gui_locale_callsite(source, target)


class PublicationCleanupTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='zenity-result-close-')))
        self.final = self.root / 'movie.mkv'
        self.final.touch()
        self.record = self.root / 'result.txt'
        self.record.write_bytes(os.fsencode(self.final) + b'\n')
        self.record.chmod(0o600)
        self.witness = CHECK.ResultWitness(self.final, None)
        self.witness.parent_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        info = os.fstat(self.witness.parent_fd)
        self.witness.parent_identity = (info.st_dev, info.st_ino)
        self.witness.result_path = self.record
        self.addCleanup(self.witness.close)
        self.close_error = OSError(errno.EIO, 'private-close-sentinel')
        self.real_close = os.close

    def close_then_report_error(self, descriptor):
        self.real_close(descriptor)
        raise self.close_error

    def test_result_close_error_cannot_commit_publication(self):
        with mock.patch.object(os, 'close', side_effect=self.close_then_report_error):
            with self.assertRaises(OSError) as raised:
                self.witness.refresh()
        self.assertIs(raised.exception, self.close_error)
        self.record.unlink()
        state = self.witness.refresh()
        self.assertIsNone(state['published_ns'])
        self.assertIsNone(state['record_sha256'])
        self.assertFalse(state['result_published'])

    def test_topology_write_and_close_preserve_first_failure(self):
        first = OSError(errno.ENOSPC, 'private write sentinel')
        second = OSError(errno.EIO, 'private close sentinel')
        stream = mock.MagicMock()
        stream.__enter__.return_value = stream
        stream.__exit__.side_effect = lambda *_: stream.close()
        stream.write.side_effect = first
        stream.close.side_effect = second
        reader = mock.Mock()
        reader.sample.return_value = {'result_candidates': []}
        witness = mock.Mock(parent_fd=None)
        witness.observe.return_value = {'result_discovered': False, 'result_published': False}
        diagnostics = CHECK.FailureDiagnostics(self.root)
        with mock.patch.object(CHECK, 'DIAGNOSTICS', diagnostics), mock.patch.object(CHECK.Watch, 'run'):
            watch = CHECK.Watch(reader, self.root / 'error.topology.jsonl', witness)
            watch.thread.join(timeout=3)
        self.assertFalse(watch.thread.is_alive())
        with mock.patch.object(Path, 'open', autospec=True, return_value=stream) as opened:
            with self.assertRaises(OSError) as raised:
                watch.sample()
            opened.assert_called_once_with(watch.path, 'a')
        stream.write.assert_called_once()
        stream.close.assert_called_once_with()
        self.assertIs(raised.exception, first)
        self.assertIs(watch.error, first)
        self.assertIs(raised.exception.__cause__, second)
        with self.assertRaises(OSError) as sticky:
            watch.sample()
        self.assertIs(sticky.exception, first)
        reader.sample.assert_called_once()
        events = diagnostics.snapshot()['events']
        self.assertEqual([(row['kind'], row['operation'], row['errno']) for row in events],
                         [('initial', 'observation-write', errno.ENOSPC),
                          ('secondary', 'observation-close', errno.EIO)])
        self.assertNotIn('sentinel', diagnostics.path.read_text())

    def test_short_read_cannot_publish_a_record_with_a_valid_prefix(self):
        expected = self.record.read_bytes()
        self.record.write_bytes(expected + b'unexpected trailing bytes')
        record = self.record.stat()
        read = os.read
        chunks = []

        def truncated(fd, size):
            self.assertTrue(os.path.samestat(os.fstat(fd), record))
            chunk = b'' if chunks else read(fd, min(len(expected), size))
            chunks.append(chunk)
            return chunk

        with mock.patch.object(os, 'read', side_effect=truncated):
            with self.assertRaisesRegex(ValueError, '^Incomplete published GUI result record$'):
                self.witness.refresh()
        self.assertEqual(b''.join(chunks), expected)
        self.assertLess(len(expected), record.st_size)
        self.assertIsNone(self.witness.published_ns)
        self.assertIsNone(self.witness.record_sha256)
        self.record.write_bytes(expected)
        self.assertTrue(self.witness.refresh()['result_published'])

    def test_failed_refresh_remains_primary_through_cleanup_and_next_sample(self):
        fault = OSError(errno.ESTALE, 'private-read-sentinel')
        diagnostic = CHECK.FailureDiagnostics(self.root)
        with mock.patch.object(CHECK, 'DIAGNOSTICS', diagnostic), mock.patch.object(CHECK.Watch, 'run'):
            watch = CHECK.Watch(None, self.root / 'success.topology.jsonl', self.witness)
            watch.thread.join()
        with mock.patch.object(os, 'read', side_effect=fault), \
                mock.patch.object(os, 'close', side_effect=self.close_then_report_error):
            with self.assertRaises(OSError) as raised:
                watch.result_state()
        self.assertIs(raised.exception, fault)
        self.assertIs(raised.exception.__cause__, self.close_error)
        for retry in (watch.result_state, watch.sample):
            with self.assertRaises(OSError) as repeated:
                retry()
            self.assertIs(repeated.exception, fault)
        with self.assertRaises(ValueError) as terminal:
            watch.finish()
        self.assertIs(terminal.exception.__cause__, fault)
        initial = diagnostic.snapshot()['events'][0]
        self.assertEqual((initial['kind'], initial['operation'], initial['errno']),
                         ('initial', 'result-refresh', errno.ESTALE))
        self.assertNotIn('sentinel', diagnostic.path.read_text())
        self.assertIsNone(self.witness.published_ns)

    def test_failed_parent_close_consumes_descriptor_once(self):
        with mock.patch.object(os, 'close', side_effect=self.close_then_report_error) as closer:
            handle = self.witness.parent_fd
            try:
                with self.assertRaises(OSError) as raised:
                    self.witness.close()
                self.assertIs(raised.exception, self.close_error)
                self.witness.close()
                closer.assert_called_once_with(handle)
            finally:
                # The injected close already released this test-owned descriptor.
                self.witness.parent_fd = None


class PublicationWitnessTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='zenity-publication-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.parent = self.root / 'gui'
        self.parent.mkdir(mode=0o700)
        self.record = self.parent / 'result.txt'
        self.final = self.root / 'native-remux.mkv'
        self.final.write_bytes(b'unconfirmed native remux bytes')
        self.engine = self.root / 'src' / 'download-video.sh'
        self.engine.parent.mkdir(mode=0o700)
        self.engine.write_text("#!/usr/bin/bash\nprintf 'publication-ready\\n'\nread -r unused\nexit 0\n")
        self.engine.chmod(0o700)
        self.enterContext(mock.patch.object(CHECK, 'PROJECT', self.root))
        self.observer = load_module('result_observer', PROJECT / 'tests/process-observer.py')
        self.addCleanup(self.observer.close_utilities)
        self.child = subprocess.Popen(
            self.child_command(),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
        self.addCleanup(self.stop_child)
        # Popen can return while exec still exposes an empty /proc cmdline.
        # Observe only after this attributed child has initialized itself.
        self.wait_child_message(self.child, b'publication-ready\n')
        self.identity = self.observer.process_row(Path(f'/proc/{self.child.pid}/stat'))
        self.reader = self.observer.Observer('owned-publication-fixture')
        self.addCleanup(self.reader.close)
        self.reader.child(self.child)
        self.state = self.reader.sample(result_engine=self.engine)
        self.assertEqual(self.state['result_candidates'], [[self.child.pid, self.identity['start'], False]])
        self.witness = CHECK.ResultWitness(self.final, self.observer)
        self.addCleanup(self.witness.close)

    def child_command(self):
        return ['/usr/bin/bash', str(self.engine), '--output-dir', str(self.root), '--machine-progress',
                '--result-file', str(self.record), '--url-file', str(self.root / 'argv-sentinel')]

    def wait_child_message(self, child, expected):
        readable, _, _ = select.select([child.stdout], [], [], 5)
        self.assertTrue(readable, 'publication fixture child did not acknowledge initialization')
        self.assertEqual(os.read(child.stdout.fileno(), 4096), expected)

    def stop_child(self, child=None):
        child = self.child if child is None else child
        try:
            child.communicate(input=b'', timeout=5)
        except BaseException as first:
            # A failed communicate may leave its bookkeeping incomplete. Reap
            # this Popen and close its pipes without retrying that operation.
            failed = []
            try:
                child.kill()
            except BaseException:
                failed.append('kill')
            for label, stream in (('stdin', child.stdin), ('stdout', child.stdout)):
                try:
                    stream.close()
                except BaseException:
                    failed.append(label)
            try:
                child.wait(timeout=5)
            except BaseException:
                failed.append('wait')
            if failed:
                first.add_note('Fixture child cleanup also failed during ' + ', '.join(failed))
            if failed or not isinstance(first, subprocess.TimeoutExpired):
                raise

    def test_child_cleanup_reaps_and_closes_pipes_after_communication_error(self):
        for explicit in (False, True):
            with self.subTest(explicit=explicit), subprocess.Popen(
                    self.child_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True) as child:
                self.wait_child_message(child, b'publication-ready\n')
                primary = OSError(errno.EIO, 'fixture communication fault')
                target = nullcontext() if explicit else mock.patch.object(self, 'child', child)
                with target, mock.patch.object(child, 'communicate', side_effect=primary) as injected:
                    with self.assertRaises(OSError) as caught:
                        self.stop_child(child if explicit else None)
                injected.assert_called_once_with(input=b'', timeout=5)
                self.assertIs(caught.exception, primary)
                self.assertEqual(child.returncode, -signal.SIGKILL)
                self.assertTrue(child.stdin.closed and child.stdout.closed)
                with self.assertRaises(ChildProcessError):
                    os.waitpid(child.pid, os.WNOHANG)

    def test_initializing_child_is_observed_only_after_exec_acknowledgement(self):
        wrapper = "shift; printf 'initializing\\n'; read -r go || exit 1; exec \"$@\""
        child = subprocess.Popen(['/usr/bin/bash', '-c', wrapper, 'bash', str(self.root/'pgid'),
                                  *self.child_command()[1:]], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, start_new_session=True)
        self.addCleanup(self.stop_child, child)
        self.wait_child_message(child, b'initializing\n')
        identity = self.observer.process_row(Path(f'/proc/{child.pid}/stat'))
        reader = self.observer.Observer('owned-exec-fixture')
        self.addCleanup(reader.close)
        reader.child(child)
        state = reader.sample(result_engine=self.engine)
        witness = CHECK.ResultWitness(self.final, self.observer)
        self.addCleanup(witness.close)
        self.assertIsNone(child.poll())
        self.assertEqual(state['result_candidates'], [])
        with mock.patch.object(witness, '_stat', side_effect=AssertionError('redundant wrapper query')):
            self.assertFalse(witness.observe(state)['result_discovered'])
        os.write(child.stdin.fileno(), b'go\n')
        self.wait_child_message(child, b'publication-ready\n')
        current = self.observer.process_row(Path(f'/proc/{child.pid}/stat'))
        self.assertEqual(current['start'], identity['start'])
        state = reader.sample(result_engine=self.engine)
        self.assertEqual(state['result_candidates'], [[child.pid, identity['start'], False]])
        observed = witness.observe(state)
        self.assertTrue(observed['result_discovered'])
        self.assertFalse(observed['result_published'])

    def test_held_operand_requires_fresh_positive_evidence_from_the_same_generation(self):
        self.assertTrue(self.witness.observe(self.state)['result_discovered'])
        state = self.reader.sample(result_engine=self.engine, admitted_result=self.record)
        self.assertEqual(state['result_candidates'], [[self.child.pid, self.identity['start'], True]])
        with mock.patch.object(self.witness, '_stat', side_effect=AssertionError('repeated generation query')):
            self.assertFalse(self.witness.observe(state)['result_published'])
            self.publish()
            self.assertTrue(self.witness.observe(state)['result_published'])
        # A different result path in a new exec of the same generation must be seen.
        wrapper = self.root / 'replacement'
        wrapper.mkdir(mode=0o700)
        self.engine.write_text("#!/usr/bin/bash\nprintf 'publication-ready\\n'\n"
                               "if read -r again && [[ $again == again ]]; then exec \"$BASH\" \"$0\" "
                               "--output-dir \"$2\" --machine-progress --result-file \"$2/replacement/result.txt\" "
                               "--url-file \"$7\"; fi\n")
        child = subprocess.Popen(self.child_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 start_new_session=True)
        self.addCleanup(self.stop_child, child)
        self.wait_child_message(child, b'publication-ready\n')
        reader = self.observer.Observer('owned-result-cycle')
        self.addCleanup(reader.close)
        reader.child(child)
        result = CHECK.ResultWitness(self.final, self.observer)
        self.addCleanup(result.close)
        before = reader.sample(result_engine=self.engine)
        result.observe(before)
        os.write(child.stdin.fileno(), b'again\n')
        self.wait_child_message(child, b'publication-ready\n')
        changed = reader.sample(result_engine=self.engine, admitted_result=self.record)
        self.assertEqual(before['result_candidates'], changed['result_candidates'])
        self.assertFalse(changed['result_candidates'][0][2])
        with self.assertRaisesRegex(ValueError, 'changed its result-file boundary'):
            result.observe(changed)

    def test_same_operand_after_parent_exchange_cannot_publish_from_the_displaced_parent(self):
        self.assertTrue(self.witness.observe(self.state)['result_discovered'])
        state = self.reader.sample(result_engine=self.engine, admitted_result=self.record)
        self.assertTrue(state['result_candidates'][0][2])
        former = self.root / 'former'
        self.parent.rename(former)
        self.parent.mkdir(mode=0o700)
        old_record = former / 'result.txt'
        old_record.write_bytes(os.fsencode(self.final) + b'\n')
        old_record.chmod(0o600)
        self.assertFalse(self.record.exists())
        for check in (lambda: self.witness.observe(state), self.witness.refresh):
            with self.assertRaisesRegex(ValueError, 'GUI replaced its result parent'):
                check()
            self.assertIsNone(self.witness.published_ns)

    def test_only_closed_native_fields_reach_the_topology_journal(self):
        pid, start, _ = self.state['result_candidates'][0]
        sentinel = 'private-native-annotation'
        for projection in ('nominal', 'root', 'row', 'pid', 'state', 'zombie', 'clock', 'gaps'):
            with self.subTest(projection=projection):
                state = dict(copy.deepcopy(self.state), known=[[pid, start]], external=[], url_in_argv=[[pid, start]])
                if projection == 'root':
                    state['unexpected'] = sentinel
                elif projection == 'row':
                    state['live'][str(pid)]['unexpected'] = sentinel
                elif projection == 'pid':
                    state['live'][sentinel] = state['live'].pop(str(pid))
                elif projection == 'state':
                    state['live'][str(pid)]['state'] = sentinel
                elif projection == 'zombie':
                    state['zombies'] = [sentinel]
                elif projection == 'clock':
                    state['monotonic_ns'] = sentinel
                elif projection == 'gaps':
                    state['argv_exit_gaps'] = sentinel
                reader = self.observer.Observer('closed-topology')
                self.addCleanup(reader.close)
                path = self.root / (projection + '.topology.jsonl')
                reply = io.BytesIO((json.dumps({'ok': state}) + '\n').encode())
                with mock.patch.object(reader._channel(), 'process', stdin=io.BytesIO(), stdout=reply), \
                        mock.patch.object(CHECK.Watch, 'run'):
                    watch = CHECK.Watch(reader, path, self.witness)
                    watch.thread.join(timeout=3)
                    if projection == 'nominal':
                        watch.sample()
                        logged = json.loads(path.read_bytes())
                        self.assertEqual(logged['url_in_argv'], [[pid, start]])
                        self.assertNotIn('result_candidates', logged)
                    else:
                        with self.assertRaises(self.observer.ObservationError) as caught:
                            watch.sample()
                        self.assertEqual((caught.exception.errno, caught.exception.origin), (errno.EIO, 'protocol'))
                        self.assertIs(watch.error, caught.exception)
                        self.assertFalse(path.exists())
                    self.assertEqual(reader.leaks, {(pid, start)})

    def test_decoded_identity_inventories_require_unique_bounded_integers(self):
        pid, start, _ = self.state['result_candidates'][0]
        for field in ('known', 'external', 'url_in_argv'):
            for invalid in ([[pid, float(start)]], [[pid, True]], [[True, start]], [[1 << 31, start]],
                            [[pid, 1 << 64]], [[pid, -1]], [[pid, start], [pid, start]], [[pid]]):
                with self.subTest(field=field, invalid=invalid):
                    reader = self.observer.Observer('typed-identities')
                    self.addCleanup(reader.close)
                    state = dict(self.state, known=[[pid, start]], external=[], url_in_argv=[[pid, start]])
                    state[field] = invalid
                    reply = io.BytesIO((json.dumps({'ok': state}) + '\n').encode())
                    reader.leaks.add((1, 2))
                    with mock.patch.object(reader._channel(), 'process', stdin=io.BytesIO(), stdout=reply):
                        with self.assertRaises(self.observer.ObservationError) as error:
                            reader.sample(result_engine=self.engine)
                    self.assertEqual((error.exception.errno, error.exception.origin), (errno.EIO, 'protocol'))
                    self.assertIs(reader.error, error.exception)
                    self.assertIn((1, 2), reader.leaks)
                    if field != 'url_in_argv':
                        self.assertIn((pid, start), reader.leaks)

    def test_rejects_unbound_or_malformed_native_candidates_with_positive_privacy_preserved(self):
        pid, start, _ = self.state['result_candidates'][0]
        for candidates in ([[pid, start + 1, False]], [[pid, start, True]], [[pid, start, 0]],
                           [[pid, start, False], [pid, start, False]], [[pid, start, False, 'private']]):
            with self.subTest(candidates=candidates):
                reader = self.observer.Observer('candidate-refusal')
                self.addCleanup(reader.close)
                state = dict(self.state, result_candidates=candidates, known=[[pid, start]], external=[],
                             url_in_argv=[[pid, start]])
                with mock.patch.object(reader._channel(), 'request', return_value=state):
                    with self.assertRaises(self.observer.ObservationError) as error:
                        reader.sample(result_engine=self.engine)
                self.assertEqual((error.exception.errno, error.exception.origin), (errno.EIO, 'protocol'))
                self.assertEqual(reader.leaks, {(pid, start)})
                self.assertIs(reader.error, error.exception)

    def publish(self, payload=None):
        temporary = self.parent / 'pending'
        temporary.write_bytes(payload if payload is not None else os.fsencode(self.final) + b'\n')
        temporary.chmod(0o600)
        os.link(temporary, self.record)
        temporary.unlink()

    def test_native_partial_is_not_publication_and_is_never_deleted(self):
        before = self.final.stat()
        payload = self.final.read_bytes()
        observed = self.witness.observe(self.state)
        self.assertTrue(observed['result_discovered'])
        self.assertFalse(observed['result_published'])
        self.assertIsNone(observed['published_ns'])
        self.witness.close()
        self.assertEqual((self.final.stat().st_dev, self.final.stat().st_ino), (before.st_dev, before.st_ino))
        self.assertEqual(self.final.read_bytes(), payload)

    def test_rejected_parent_keeps_its_primary_error_when_close_fails(self):
        self.parent.chmod(0o750)
        parent = self.parent.stat()
        closed = []
        close = os.close
        secondary = OSError(errno.EIO, 'late test close')

        def close_parent(handle):
            info = os.fstat(handle)
            close(handle)
            if (info.st_dev, info.st_ino) == (parent.st_dev, parent.st_ino):
                closed.append(handle)
                raise secondary

        with mock.patch.object(os, 'close', close_parent):
            with self.assertRaisesRegex(ValueError, 'GUI result parent is not private') as refused:
                self.witness.observe(self.state)
        self.assertIs(refused.exception.__cause__, secondary)
        self.assertEqual(len(closed), 1)
        with self.assertRaises(OSError) as released:
            os.fstat(closed[0])
        self.assertEqual(released.exception.errno, errno.EBADF)
        self.assertIsNone(self.witness.parent_fd)
        self.assertIsNone(self.witness.result_path)
        self.assertIsNone(self.witness.published_ns)

    def test_atomic_record_is_observed_and_survives_gui_cleanup(self):
        self.witness.observe(self.state)
        payload = os.fsencode(self.final) + b'\n'
        self.publish(payload)
        published = self.witness.refresh()
        self.assertTrue(published['result_published'])
        self.assertGreater(published['published_ns'], 0)
        self.assertEqual(published['record_sha256'], hashlib.sha256(payload).hexdigest())
        self.record.unlink()
        self.parent.rmdir()
        self.assertEqual(self.witness.refresh(), published)
        self.assertNotIn('argv-sentinel', json.dumps(published))

    def test_fault_measurements_use_only_the_held_parent_and_do_not_commit(self):
        reader = mock.Mock()
        with mock.patch.object(CHECK.Watch, 'run'):
            watch = CHECK.Watch(reader, self.root / 'error.topology.jsonl', self.witness)
            watch.thread.join(timeout=3)
        self.assertFalse(watch.thread.is_alive())
        original = self.observer.ObservationError(errno.ESRCH)
        reader.sample.side_effect = original
        with self.assertRaises(self.observer.ObservationError) as refused:
            watch.sample()
        reader.sample.assert_called_once_with(result_engine=self.engine, admitted_result=None)
        self.assertIs(refused.exception, original)
        self.assertIs(watch.error, original)

        def measure(expected, child):
            packet = CHECK.fault_before_rescue('error', self.child, watch)
            CHECK.validate_fault_measurement(packet, 'error', 'before-rescue')
            self.assertEqual((packet['result'], packet['child']), (expected, child))
            self.assertIs(packet['qualifying'], False)
            self.assertNotIn(str(self.root), json.dumps(packet))
            self.assertNotIn('sentinel', json.dumps(packet))
            self.assertIsNone(self.witness.published_ns)
            self.assertIsNone(self.witness.record_sha256)
            self.assertIs(watch.error, original)

        live = dict(state='running', status=None)
        with mock.patch.object(os, 'open', side_effect=AssertionError('reopened unacquired result parent')):
            measure('parent-not-acquired', live)
        # A new observation lifetime admits the still-absent record before the
        # injected error. Later measurements can only use that owned parent.
        with mock.patch.object(CHECK.Watch, 'run'):
            watch = CHECK.Watch(self.reader, self.root / 'error.topology.jsonl', self.witness)
            watch.thread.join(timeout=3)
        self.assertFalse(watch.thread.is_alive())
        initial = watch.sample()
        self.assertIs(initial['result_discovered'], True)
        self.assertIs(initial['result_published'], False)
        original = self.observer.ObservationError(errno.ESRCH)
        with mock.patch.object(self.reader, 'sample', side_effect=original) as injection:
            with self.assertRaises(self.observer.ObservationError) as refused:
                watch.sample()
            injection.assert_called_once_with(result_engine=self.engine, admitted_result=self.record)
        self.assertIs(refused.exception, original)
        self.assertIs(watch.last, initial)
        measure('record-absent', live)
        with watch.lock:
            measure('unknown', live)
        self.publish(b'private-sentinel')
        measure('unknown', live)
        self.record.unlink()
        # Replace the visible directory. Only the admitted original is readable.
        saved = self.root / 'old'
        self.parent.rename(saved)
        self.parent.mkdir(mode=0o700)
        self.publish()
        measure('record-absent', live)
        (saved / 'result.txt').write_bytes(os.fsencode(self.final) + b'\n')
        (saved / 'result.txt').chmod(0o600)
        measure('record-verified', live)
        # Let the child exit by EOF and observe readiness without reaping it.
        self.child.stdin.close()
        self.child.stdin = None
        handle = os.pidfd_open(self.child.pid)
        try:
            poller = select.poll()
            poller.register(handle, select.POLLIN)
            self.assertTrue(poller.poll(3000))
            self.assertIsNone(self.child.returncode)
        finally:
            os.close(handle)
        measure('record-verified', dict(state='exited', status=0))
        with mock.patch.object(self.child, 'poll', side_effect=OSError(errno.EIO, 'private-sentinel')):
            measure('record-verified', dict(state='unknown', status=None))

    def test_record_payload_mode_and_symlink_are_not_success_evidence(self):
        self.witness.observe(self.state)
        self.publish(b'/different/finished.mkv\n')
        with self.assertRaises(ValueError):
            self.witness.refresh()
        self.record.unlink()
        self.publish()
        self.record.chmod(0o644)
        with self.assertRaises(ValueError):
            self.witness.refresh()
        self.record.unlink()
        self.record.symlink_to(self.final)
        with self.assertRaises((OSError, ValueError)):
            self.witness.refresh()
        self.assertEqual(self.final.read_bytes(), b'unconfirmed native remux bytes')

    def test_second_stat_refusal_reaches_public_watch_evidence(self):
        self.publish()  # Publication still needs two matching identity reads.
        public = dict(schema=3, complete=True, errno=errno.EIO, operation='stat_group',
                      phase='query', source='unknown')
        private = dict(pid=89123451, tid=89123452, start=89123453, task_start=89123454)
        native = dict(errno=errno.EIO, operation='stat_group', phase='query', source='unknown', **private)
        tokens = ('private-response-sentinel', 'https://private.invalid/fixture',
                  'PRIVATE_FIXTURE_ENV=sentinel', '123 (private-stat) R 456')
        sentinel = ' '.join(tokens)
        valid = (json.dumps({'ok': self.identity['start']}) + '\n').encode()
        cases = (
            # The native query has no proved start time. A separate synthetic
            # packet exercises privacy even when all four coordinates are set.
            ('native', {'error': dict(native, pid=self.child.pid, tid=self.child.pid, start=0, task_start=0)},
             'native', errno.EIO),
            ('native-coordinates', {'error': native}, 'native', errno.EIO),
            ('stat-open', {'error': dict(native, operation='generation_stat_open', errno=errno.ESRCH)},
             'native', errno.ESRCH),
            ('stat-read', {'error': dict(native, operation='generation_stat_read', errno=errno.ESRCH)},
             'native', errno.ESRCH),
            ('truncated', b'{"error":"private-response-sentinel"', 'protocol', errno.EIO),
            ('invalid-error', {'error': dict(native, extra=sentinel)}, 'protocol', errno.EIO),
            ('invalid-row', {'ok': {'start': self.identity['start'], 'private': sentinel}}, 'protocol', errno.EIO),
            ('flush', None, 'transport', errno.EPIPE),
            ('read', None, 'transport', errno.EACCES),
        )
        for case, response, origin, number in cases:
            for sink_fails in (False, True):
                with self.subTest(case=case, sink_fails=sink_fails), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    exported = root / 'export'
                    exported.mkdir()
                    diagnostic = CHECK.FailureDiagnostics(root)
                    diagnostic.register_observer(self.observer, include_result_stat=True)
                    second = response if isinstance(response, bytes) else (json.dumps(response) + '\n').encode()
                    stdin, stdout = io.BytesIO(), io.BytesIO(valid + second + valid * 2)
                    request = mock.Mock(wraps=stdin)
                    reply = mock.Mock(wraps=stdout)
                    if case == 'flush':
                        request.flush.side_effect = (None, OSError(number, sentinel), None, None)
                    if case == 'read':
                        reply.readline.side_effect = (valid, OSError(number, sentinel), valid, valid)
                    channel = self.observer._utility()
                    result = CHECK.ResultWitness(self.final, self.observer)
                    self.addCleanup(result.close)
                    state_reader = mock.Mock()
                    state_reader.sample.return_value = self.state
                    storage = (mock.patch.object(diagnostic, '_append', side_effect=OSError(errno.ENOSPC, sentinel))
                               if sink_fails else nullcontext())
                    watched_argv = Path(f'/proc/{self.child.pid}/cmdline')
                    reads = []
                    read_bytes = CHECK.read_engine_argv

                    def observe_read(path):
                        data = read_bytes(path)
                        if path == watched_argv:
                            reads.append(path)
                        return data

                    stamps = []
                    with mock.patch.object(channel, 'process', stdin=request, stdout=reply), \
                            mock.patch.object(CHECK, 'DIAGNOSTICS', diagnostic), storage, \
                            mock.patch.object(CHECK, 'read_engine_argv', observe_read), \
                            record_public_clock(stamps), \
                            mock.patch.object(diagnostic, 'capture', wraps=diagnostic.capture) as captured:
                        watch = CHECK.Watch(state_reader, root / 'success.topology.jsonl', result)
                        watch.thread.join(timeout=3)
                        self.assertFalse(watch.thread.is_alive())
                        self.assertEqual(reads, [watched_argv])
                        self.assertEqual(stdin.getvalue().splitlines(), [f'STAT {self.child.pid} GENERATION'.encode()] * 2)
                        self.assertIsNone(watch.last)
                        self.assertIsNone(result.parent_fd)
                        self.assertIsNone(result.published_ns)
                        with self.assertRaises(ValueError) as propagated:
                            watch.check()
                        self.assertIsInstance(watch.error, self.observer.ObservationError)
                        self.assertIs(propagated.exception.__cause__, watch.error)
                        self.assertEqual(watch.error.errno, number)
                        self.assertIs(captured.call_args_list[0].args[3], watch.error)
                        with self.assertRaises(ValueError) as final:
                            watch.finish()
                        self.assertIs(final.exception.__cause__, watch.error)
                        with self.assertRaises(self.observer.ObservationError) as repeated:
                            watch.sample()
                        self.assertIs(repeated.exception, watch.error)
                        with self.assertRaises(self.observer.ObservationError) as refresh:
                            watch.result_state()
                        self.assertIs(refresh.exception, watch.error)
                        self.assertIsNone(result.published_ns)
                        saved = diagnostic.snapshot()
                    first = saved['events'][0]
                    expected = dict(stage='after-argv', origin=origin, errno=number)
                    if origin == 'native':
                        expected['native'] = dict(public, operation=response['error']['operation'], errno=number)
                    self.assertEqual(first['stat_failure'], expected)
                    self.assertEqual((first['kind'], first['operation'], first['errno']),
                                     ('initial', 'result-observe', number))
                    self.assertTrue(all(e['first_sequence'] == first['sequence'] for e in saved['events']))
                    self.assertEqual(saved['complete'], not sink_fails)
                    if sink_fails:
                        self.assertTrue(any(e['operation'] == 'diagnostic-write' and e['errno'] == errno.ENOSPC
                                            for e in saved['events'][1:]))
                    else:
                        self.assertEqual(json.loads(diagnostic.path.read_text().splitlines()[0]), first)
                    CHECK.write_json(root / 'watch-first-failure-summary.json', saved)
                    CHECK.export_evidence(root, exported, dict(passed=False, scenarios=[], errors=[]))
                    self.assertFalse(json.loads((exported / 'summary.json').read_bytes())['passed'])
                    paths = list(exported.iterdir())
                    diagnostics = {'watch-first-failure-summary.json', 'watch-first-failure.jsonl'}
                    self.assertTrue(diagnostics <= {path.name for path in paths}, 'Missing public STAT diagnostic')
                    for path in paths:
                        data = path.read_bytes()
                        self.assertFalse(any(os.fsencode(token) in data for token in
                                             (*tokens, 'argv-sentinel', str(self.record), str(watched_argv))),
                                         'Private STAT text reached the public export')
                        admitted = []
                        if path.name in diagnostics:
                            if path.suffix == '.jsonl':
                                events = [json.loads(line, object_pairs_hook=unique_diagnostic_fields)
                                          for line in data.splitlines()]
                                admitted = [] if sink_fails else stamps
                            else:
                                events = json.loads(data, object_pairs_hook=unique_diagnostic_fields)['events']
                                admitted = stamps
                            remove_recorded_clocks(events, 'monotonic_ns', admitted)
                        # Every admitted stamp is an exact JSON integer. Preserve the byte scan
                        # everywhere else, including strings and unrecognized fields.
                        clock_bytes = [str(stamp).encode('ascii') for stamp in admitted]
                        for value in private.values():
                            marker = str(value).encode('ascii')
                            self.assertTrue(data.count(marker) == sum(stamp.count(marker) for stamp in clock_bytes),
                                            'Private STAT coordinates reached the public export')
                    self.assertFalse((exported / 'success.topology.jsonl').exists())

    def test_watch_check_cannot_record_a_propagation_as_initial(self):
        diagnostic = CHECK.FailureDiagnostics(self.root)
        diagnostic.register_observer(self.observer, include_result_stat=True)
        reader = mock.Mock()
        reader.sample.return_value = self.state
        wire = dict(errno=errno.EIO, operation='stat_group', phase='query', source='unknown',
                    pid=self.child.pid, tid=self.child.pid, start=0, task_start=0)
        reply = io.BytesIO((json.dumps({'error': wire}) + '\n').encode())
        initial, release = threading.Event(), threading.Event()
        capture = diagnostic.capture

        def pause_before_initial(label, phase, operation, error, *args, **kwargs):
            if operation == 'result-observe':
                initial.set()
                if not release.wait(5):
                    raise AssertionError('primary diagnostic was not released')
            return capture(label, phase, operation, error, *args, **kwargs)

        with mock.patch.object(self.observer._utility(), 'process', stdin=io.BytesIO(), stdout=reply), \
                mock.patch.object(CHECK, 'DIAGNOSTICS', diagnostic), \
                mock.patch.object(diagnostic, 'capture', side_effect=pause_before_initial):
            watch = CHECK.Watch(reader, self.root / 'success.topology.jsonl', self.witness)
            try:
                self.assertTrue(initial.wait(3))
                try:
                    watch.check()
                except ValueError as pending:
                    self.assertIs(pending.__cause__, watch.error)
            finally:
                release.set()
                watch.thread.join(timeout=3)
            self.assertFalse(watch.thread.is_alive())
            with self.assertRaises(ValueError) as propagated:
                watch.check()
            self.assertIs(propagated.exception.__cause__, watch.error)
        events = diagnostic.snapshot()['events']
        self.assertEqual((events[0]['kind'], events[0]['operation'], events[0]['errno']),
                         ('initial', 'result-observe', errno.EIO))
        self.assertEqual(events[0]['stat_failure']['stage'], 'before-argv')
        later = events[1:]
        self.assertTrue(
            len(later) == 1 and (later[0].get('kind'), later[0].get('operation')) == ('propagation', 'watch-check')
            and type(events[0].get('sequence')) is int and type(later[0].get('first_sequence')) is int
            and later[0]['first_sequence'] == events[0]['sequence'] == 1
            and type(later[0].get('sequence')) is int and later[0]['sequence'] == 2,
            'Expected one watch-check propagation linked to the initial failure')
        stored = [json.loads(line, object_pairs_hook=unique_diagnostic_fields)
                  for line in diagnostic.path.read_bytes().splitlines()]
        self.assertTrue(json.dumps(stored, sort_keys=True) == json.dumps(events, sort_keys=True),
                        'Stored failure events differ from the observed chronology')
        self.assertIsNone(self.witness.published_ns)

    def test_first_stat_refusal_precedes_argv_and_respects_diagnostic_options(self):
        wire = dict(errno=errno.ESRCH, operation='generation_stat_read', phase='query', source='unknown',
                    pid=self.child.pid, tid=self.child.pid, start=0, task_start=0)
        for enabled in (False, True):
            with self.subTest(primitive=enabled), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                diagnostic = CHECK.FailureDiagnostics(root)
                diagnostic.register_observer(self.observer, include_result_stat=enabled)
                reader = mock.Mock()
                reader.sample.return_value = self.state
                stream = io.BytesIO((json.dumps({'error': wire}) + '\n').encode())
                sent = io.BytesIO()
                with mock.patch.object(self.observer._utility(), 'process', stdin=sent, stdout=stream), \
                        mock.patch.object(CHECK, 'DIAGNOSTICS', diagnostic), mock.patch.object(CHECK, 'read_engine_argv') as read:
                    watch = CHECK.Watch(reader, root / 'success.topology.jsonl', self.witness)
                    watch.thread.join(timeout=3)
                    self.assertFalse(watch.thread.is_alive())
                    read.assert_not_called()
                self.assertEqual(sent.getvalue().splitlines(), [f'STAT {self.child.pid} GENERATION'.encode()])
                self.assertIsInstance(watch.error, self.observer.ObservationError)
                self.assertIsNone(watch.last)
                first, = diagnostic.snapshot()['events']
                if enabled:
                    self.assertEqual(first['stat_failure']['stage'], 'before-argv')
                    self.assertEqual(first['stat_failure']['native']['operation'], 'generation_stat_read')
                else:
                    self.assertNotIn('stat_failure', first)

    def test_absent_or_changed_second_generation_cannot_admit_result(self):
        self.publish()
        for second in (None, self.identity['start'] + 1):
            with self.subTest(generation=second):
                replies = [self.identity['start'], second]
                stream = io.BytesIO(b''.join((json.dumps({'ok': start}) + '\n').encode() for start in replies))
                sent = io.BytesIO()
                with mock.patch.object(self.observer._utility(), 'process', stdin=sent, stdout=stream):
                    state = self.witness.observe(self.state)
                self.assertEqual(sent.getvalue().splitlines(), [f'STAT {self.child.pid} GENERATION'.encode()] * 2)
                self.assertIsNone(self.witness.parent_fd)
                self.assertFalse(state['result_discovered'] or state['result_published'])

    def test_result_argv_io_is_not_a_utility_stat_response(self):
        diagnostic = CHECK.FailureDiagnostics(self.root)
        diagnostic.register_observer(self.observer, include_result_stat=True)
        reader = mock.Mock()
        reader.sample.return_value = self.state
        refused = OSError(errno.EIO, 'private-argv-sentinel')
        with mock.patch.object(CHECK, 'DIAGNOSTICS', diagnostic), mock.patch.object(CHECK, 'read_engine_argv', side_effect=refused):
            watch = CHECK.Watch(reader, self.root / 'success.topology.jsonl', self.witness)
            watch.thread.join(timeout=3)
            self.assertIs(watch.error, refused)
        first, = diagnostic.snapshot()['events']
        self.assertEqual((first['operation'], first['errno']), ('result-observe', errno.EIO))
        self.assertNotIn('stat_failure', first)
        self.assertNotIn('private-argv-sentinel', diagnostic.path.read_text())

    def test_nominal_stat_observes_the_atomic_result_through_watch(self):
        payload = os.fsencode(self.final) + b'\n'
        self.publish(payload)
        diagnostic = CHECK.FailureDiagnostics(self.root)
        diagnostic.register_observer(self.observer, include_result_stat=True)
        reader = mock.Mock()
        reader.sample.side_effect = lambda **_: copy.deepcopy(self.state)
        with mock.patch.object(CHECK, 'DIAGNOSTICS', diagnostic):
            watch = CHECK.Watch(reader, self.root / 'success.topology.jsonl', self.witness)
            row = watch.finish()
        self.assertIsNone(watch.error)
        self.assertTrue(row['result_discovered'] and row['result_published'])
        self.assertEqual(row['record_sha256'], hashlib.sha256(payload).hexdigest())
        self.assertEqual(diagnostic.snapshot()['events'], [])

    def test_generation_decoder_is_reserved_to_the_stat_projection(self):
        channel = self.observer._utility()
        pid = self.child.pid
        refusal = dict(errno=errno.EINVAL, operation='protocol', phase='protocol',
                       source='unknown', pid=0, tid=0, start=0, task_start=0)
        for command, packet, stat_query, generation, snapshot in (
                (f'STAT {pid} GENERATION', {'ok': self.identity['start']}, True, True, False),
                (f'STAT {pid}', {'ok': self.identity}, True, False, False),
                (f'TOKEN {pid} 583d79', {'ok': False}, False, False, False),
                (f'TOKEN {pid} GENERATION', {'error': refusal}, False, False, False),
                ('SNAPSHOT', {'ok': {str(pid): self.identity}}, False, False, True),
                (f'TOKEN {pid} SNAPSHOT', {'error': refusal}, False, False, False)):
            wire = (json.dumps(packet) + '\n').encode()
            with self.subTest(command=command), io.BytesIO(wire) as stream, io.BytesIO() as sent, \
                    mock.patch.object(channel, 'process', stdin=sent, stdout=stream), \
                    mock.patch.object(channel, '_reply', wraps=channel._reply) as decode:
                if 'error' in packet:
                    with self.assertRaises(self.observer.ObservationError) as caught:
                        channel.request(command)
                    self.assertEqual(caught.exception.errno, errno.EINVAL)
                else:
                    self.assertEqual(channel.request(command), packet['ok'])
                self.assertEqual(sent.getvalue(), command.encode('ascii') + b'\n')
                decode.assert_called_once_with(wire, stat=stat_query, generation=generation,
                                             snapshot=snapshot, sample_command=command)

    def test_stat_wire_refuses_ambiguous_or_invalid_shapes(self):
        decode = self.observer._Connection._reply
        wire = dict(errno=errno.EIO, operation='stat_group', phase='query', source='unknown',
                    pid=self.child.pid, tid=self.child.pid, start=0, task_start=0)
        for row in (dict(reversed(list(self.identity.items()))), None):
            self.assertEqual(decode((json.dumps({'ok': row}) + '\n').encode(), stat=True), row)
        for start in (None, 1, self.identity['start'], (1 << 64) - 1):
            self.assertEqual(decode((json.dumps({'ok': start}) + '\n').encode(), stat=True, generation=True), start)
        for invalid in (0, -1, True, 1 << 64, '42', self.identity):
            with self.subTest(generation=invalid):
                with self.assertRaises(self.observer.ObservationError) as caught:
                    decode((json.dumps({'ok': invalid}) + '\n').encode(), stat=True, generation=True)
                self.assertEqual((caught.exception.errno, caught.exception.origin), (errno.EIO, 'protocol'))
        packets = [{'error': item} for item in (list(wire.items()), dict(wire, complete=True),
                                               dict(wire, schema=3), dict(wire, errno=True))]
        packets += [{'ok': item} for item in (dict(self.identity, start=True), dict(self.identity, start=1 << 64),
                                             dict(self.identity, group=1 << 32), dict(self.identity, state='ZX'),
                                             dict(self.identity, session=-1), [])]
        raw = [(json.dumps(packet) + '\n').encode() for packet in packets]
        raw.append(b'{"ok":null,"ok":null}\n')
        for index, payload in enumerate(raw):
            with self.subTest(index=index):
                with self.assertRaises(self.observer.ObservationError) as caught:
                    decode(payload, stat=True)
                self.assertEqual((caught.exception.errno, caught.exception.origin, caught.exception.detail),
                                 (errno.EIO, 'protocol', None))

    def test_pid_identity_mismatch_cannot_read_another_command_line(self):
        state = copy.deepcopy(self.state)
        state['live'][str(self.child.pid)]['start'] += 1
        state['result_candidates'][0][1] += 1
        original = CHECK.read_engine_argv

        def read(path):
            if path == Path(f'/proc/{self.child.pid}/cmdline'):
                raise AssertionError('unattributed argv was inspected')
            return original(path)

        with mock.patch.object(CHECK, 'read_engine_argv', read):
            observed = self.witness.observe(state)
        self.assertFalse(observed['result_discovered'])
        self.assertFalse(observed['result_published'])

    def test_fifo_result_is_refused_without_waiting_for_a_writer(self):
        code = '''import importlib.util, os, pathlib, sys
spec = importlib.util.spec_from_file_location("qualification", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
observer = module.load_module("observer", "process-observer.py")
pid = sys.argv[3]
identity = observer.process_row(pathlib.Path("/proc") / pid / "stat")
module.PROJECT = pathlib.Path(sys.argv[2]).parent
witness = module.ResultWitness(pathlib.Path(sys.argv[2]), observer)
try:
    baseline = witness.observe({"live": {pid: identity}, "result_candidates": [[int(pid), identity['start'], False]]})
    if not baseline['result_discovered'] or baseline['result_published'] or witness.parent_fd is None:
        raise AssertionError('FIFO fixture did not acquire the unpublished result parent')
    os.mkfifo('result.txt', 0o600, dir_fd=witness.parent_fd)
    try:
        witness.refresh()
    except ValueError as error:
        if str(error) != 'Invalid published GUI result identity':
            raise
    else:
        raise AssertionError('FIFO was accepted as a published GUI result')
    if witness.published_ns is not None or witness.record_sha256 is not None:
        raise AssertionError('FIFO refusal committed publication')
finally:
    active = first = sys.exception()
    for phase, close in (('result witness', witness.close), ('observer utilities', observer.close_utilities)):
        try:
            close()
        except BaseException as error:
            if first is None:
                first = error
            else:
                first.add_note('Secondary FIFO fixture cleanup failure during ' + phase)
    if active is None and first is not None:
        raise first
'''
        completed = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(DRIVER),
                                    str(self.final), str(self.child.pid)],
                                   capture_output=True, text=True, timeout=5)
        self.assertEqual(completed.returncode, 0, completed.stderr)


class ManualEvidencePrivacyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = (PROJECT / 'tests/zenity-real-session-qualification.sh').read_text()
        start = source.index('    if [[ -d ${SESSION_ROOT}/state ]]; then',
                             source.index('    assert_no_residual_processes "${evidence_dir}"'))
        end = source.index("    printf '\\nGUI process exited", start)
        cls.gate = source[start:end]

    def exercise_gate(self, payload, location='stderr', scanner_failure=False):
        with tempfile.TemporaryDirectory(prefix='manual-privacy-gate-') as temporary:
            root = Path(temporary)
            state, evidence_dir = root / 'state', root / 'evidence'
            state.mkdir(mode=0o700)
            evidence_dir.mkdir(mode=0o700)
            paths = {'stdout': root / 'gui.stdout', 'stderr': root / 'gui.stderr',
                     'state': state / 'download.log'}
            baseline = b'Synthetic clean diagnostic\n'
            for path in paths.values():
                path.write_bytes(baseline)
            paths[location].write_bytes(payload)
            program = r'''
set -euo pipefail
SESSION_ROOT=$1
evidence_dir=$SESSION_ROOT/evidence
raw_gui_stdout=$SESSION_ROOT/gui.stdout
raw_gui_stderr=$SESSION_ROOT/gui.stderr
leak_file=$evidence_dir/privacy-findings.txt
state_url_hits=0
: >"${leak_file}"
fail_test() { printf '%s\n' "$1" >&2; exit 65; }
'''
            if scanner_failure:
                program += r'''
scan_failure_path=$2
grep() {
    if [[ ${*: -1} == "${scan_failure_path}" ]]; then
        printf '%s\n' "${SCAN_FAILURE_OUTPUT}" >"${SESSION_ROOT}/scanner-failure-mode" || return 74
        [[ ${SCAN_FAILURE_OUTPUT} != partial ]] || printf 'partial scanner output\n'
        return 2
    fi
    command grep "$@"
}
'''
                program = 'SCAN_FAILURE_OUTPUT=' + scanner_failure + '\n' + program
            failure_path = state if location == 'state' else paths[location]
            result = subprocess.run(['bash', '-s', '--', str(root), str(failure_path)],
                                    input=program + self.gate, text=True,
                                    capture_output=True, timeout=10)
            exported = [evidence_dir / 'gui.stdout', evidence_dir / 'gui.stderr']
            private_fixture = b'SYNTHETIC_PRIVATE_URL' in payload
            if scanner_failure or private_fixture:
                self.assertEqual(result.returncode, 65, 'Unexpected privacy gate refusal status')
                self.assertTrue({'gui.stdout', 'gui.stderr'}.isdisjoint(os.listdir(evidence_dir)),
                                'Private diagnostic entry published')
                private_output = 'SYNTHETIC_PRIVATE_URL' in result.stdout + result.stderr
                self.assertFalse(private_output, 'Private marker in public gate output')
                if scanner_failure:
                    marker = root / 'scanner-failure-mode'
                    self.assertTrue(not marker.is_symlink() and marker.is_file(), 'Scanner failure injection was not observed')
                    mode = scanner_failure.encode('ascii') + b'\n'
                    with marker.open('rb') as stream:
                        self.assertTrue(stream.read(len(mode) + 1) == mode, 'Unexpected scanner failure injection mode')
                    self.assertTrue('privacy scan' in result.stderr, 'Missing scanner-refusal diagnostic')
            else:
                self.assertEqual(result.returncode, 0, 'Unexpected clean privacy gate status')
                self.assertTrue(all(not path.is_symlink() and path.is_file() for path in exported),
                                'Missing regular public GUI diagnostic')
                for name in ('stdout', 'stderr'):
                    expected = payload if name == location else baseline
                    with (evidence_dir / ('gui.' + name)).open('rb') as stream:
                        self.assertTrue(stream.read(len(expected) + 1) == expected,
                                        'Unexpected public GUI diagnostic content')
            expected_finding = b''
            if private_fixture and not scanner_failure:
                expected_finding = (b'potential-url-in-retained-state\n' if location == 'state' else
                                    b'potential-url-in-gui-diagnostic file=gui.' + location.encode('ascii') + b'\n')
            findings = evidence_dir / 'privacy-findings.txt'
            self.assertTrue(not findings.is_symlink() and findings.is_file(), 'Missing public findings file')
            with findings.open('rb') as stream:
                self.assertTrue(stream.read(len(expected_finding) + 1) == expected_finding,
                                'Unexpected public privacy findings')

    def test_clean_diagnostics_are_preserved(self):
        self.exercise_gate(b'Useful diagnostic, without a URL\n')

    def test_url_case_and_binary_boundaries_are_refused(self):
        for location in ('stdout', 'stderr', 'state'):
            for scheme in (b'https', b'HTTPS', b'hTtPs', b'HTTP'):
                with self.subTest(location=location, scheme=scheme):
                    self.exercise_gate(b'\0\xff' + scheme +
                                       b'://example.invalid/SYNTHETIC_PRIVATE_URL\n', location)

    def test_scanner_error_cannot_authorize_archiving(self):
        for location in ('stdout', 'stderr', 'state'):
            for failure in ('silent', 'partial'):
                with self.subTest(location=location, failure=failure):
                    self.exercise_gate(b'Clean diagnostic\n', location, scanner_failure=failure)


class PrivacyAndCleanupTests(unittest.TestCase):
    def test_private_gui_diagnostics_and_state_gate_artifact_publication(self):
        for location in ('clean', 'diagnostics', 'state'):
            with self.subTest(location=location), tempfile.TemporaryDirectory(prefix='zenity-privacy-') as temporary:
                root = Path(temporary)
                state = root / 'state'
                state.mkdir(mode=0o700)
                private = root / 'private-diagnostics'
                private.mkdir()
                raw = private / 'trial.raw'
                raw.write_bytes(b'bounded diagnostic\n')
                retained = state / 'download.log'
                retained.write_bytes(b'safe retained log\n')
                if location == 'diagnostics':
                    raw.write_bytes(b'HTTP://secret.invalid/private-token\n')
                elif location == 'state':
                    retained.write_bytes(b'https://secret.invalid/private-token\n')
                expected = (location != 'diagnostics', location != 'state')
                verdict = CHECK.privacy_evidence(root, raw)
                self.assertTrue(isinstance(verdict, tuple) and len(verdict) == 2, 'Expected two privacy verdicts')
                self.assertTrue(verdict[0] is expected[0], 'Unexpected diagnostics privacy verdict')
                self.assertTrue(verdict[1] is expected[1], 'Unexpected retained-state privacy verdict')
                self.assertTrue(raw.name not in os.listdir(private), 'Private diagnostic escaped qualification cleanup')
                exported = root / 'trial.log'
                if location == 'clean':
                    self.assertTrue(not exported.is_symlink() and exported.is_file(), 'Missing regular public diagnostic')
                    content = b'bounded diagnostic\n'
                    with exported.open('rb') as stream:
                        self.assertTrue(stream.read(len(content) + 1) == content, 'Unexpected public diagnostic content')
                else:
                    self.assertTrue(exported.name not in os.listdir(root), 'Unexpected public diagnostic entry')

    def test_retained_state_symlink_cannot_authorize_clean_evidence(self):
        with tempfile.TemporaryDirectory(prefix='zenity-privacy-') as temporary:
            root = Path(temporary)
            (root / 'state').mkdir(mode=0o700)
            raw = root / 'trial.raw'
            raw.write_bytes(b'clean diagnostic\n')
            (root / 'state/alias').symlink_to(raw)
            with self.assertRaises(ValueError):
                CHECK.privacy_evidence(root, raw)
            self.assertFalse((root / 'trial.log').exists())

    def test_unreadable_state_directory_cannot_be_reported_clean(self):
        with tempfile.TemporaryDirectory(prefix='zenity-privacy-') as temporary:
            root = Path(temporary)
            state = root / 'state'
            state.mkdir(mode=0o700)
            denied = state / 'denied'
            denied.mkdir(mode=0o700)
            (denied / 'download.log').write_bytes(b'https://secret.invalid/private-token\n')
            raw = root / 'trial.raw'
            raw.write_bytes(b'clean diagnostic\n')
            denied_identity = denied.stat()
            root_bypasses_modes = os.geteuid() == 0
            scan = os.scandir
            denials = []

            def same_directory(path, dir_fd):
                try:
                    info = (os.fstat(path) if isinstance(path, int) else
                            os.stat(path, dir_fd=dir_fd, follow_symlinks=False))
                except OSError:
                    return False
                return os.path.samestat(info, denied_identity)

            def observe(operation, path, *args, **kwargs):
                if root_bypasses_modes and operation is scan and same_directory(path, None):
                    error = PermissionError(errno.EACCES, 'injected unreadable fixture directory')
                    denials.append(error)
                    raise error
                try:
                    return operation(path, *args, **kwargs)
                except PermissionError as error:
                    if error.errno == errno.EACCES and same_directory(path, kwargs.get('dir_fd')):
                        denials.append(error)
                    raise

            # A native denial may occur at openat before fd-based enumeration.
            # Root needs an injected denial on the same directory.
            denied.chmod(0)
            try:
                with (mock.patch.object(os, 'scandir', new=partial(observe, scan)),
                      mock.patch.object(os, 'open', new=partial(observe, os.open))):
                    with self.assertRaises(PermissionError) as preflight:
                        with os.scandir(denied) as entries:
                            list(entries)
                    self.assertTrue(any(error is preflight.exception for error in denials),
                                    'Could not establish EACCES on the private state directory')
                    denials.clear()
                    # The error text can be private. Admit only the EACCES object
                    # observed on the fixture directory.
                    with self.assertRaises((OSError, ValueError)) as refused:
                        CHECK.privacy_evidence(root, raw)
                    self.assertTrue(any(error is refused.exception for error in denials),
                                    'State scan did not propagate the target directory denial')
                self.assertTrue('trial.log' not in os.listdir(root), 'Public report present after failed state scan')
            finally:
                denied.chmod(0o700)

    def test_export_copy_failure_invalidates_both_summary_locations(self):
        with tempfile.TemporaryDirectory(prefix='zenity-export-') as temporary:
            base = Path(temporary)
            root, exported = base / 'private', base / 'exported'
            root.mkdir(mode=0o700)
            exported.mkdir(mode=0o700)
            summary = {'schema': 1, 'passed': True, 'failure': None, 'scenarios': []}
            for directory in (root, exported):
                CHECK.write_json(directory / 'summary.json', summary)
            (root / 'trial.log').write_bytes(b'qualified diagnostic\n')

            def broken_copy(source, destination):
                destination.write(source.read(3))
                raise OSError('injected artifact copy failure')

            with mock.patch.object(CHECK.shutil, 'copyfileobj', side_effect=broken_copy):
                with self.assertRaisesRegex(OSError, 'artifact copy failure'):
                    CHECK.export_evidence(root, exported, summary)
            self.assertEqual((exported / 'trial.log').read_bytes(), b'qua')
            for directory in (root, exported):
                self.assertIs(json.loads((directory / 'summary.json').read_text())['passed'], False)

    def test_export_rollback_interruption_preserves_initial_error_and_invalidates_summaries(self):
        with tempfile.TemporaryDirectory(prefix='zenity-export-') as temporary:
            base = Path(temporary)
            root, exported = base / 'private', base / 'exported'
            root.mkdir(mode=0o700)
            exported.mkdir(mode=0o700)
            (root / 'trial.log').write_bytes(b'qualified diagnostic\n')
            original_write = CHECK.write_json
            primary = OSError(5, 'synthetic original export failure')
            rollback = False

            def failing_write(path, value):
                nonlocal rollback
                if path.name == 'summary.json' and rollback:
                    raise SystemExit(0)
                original_write(path, value)
                if path.name == 'summary.json' and value['passed'] is True:
                    rollback = True
                    raise primary

            summary = {'schema': 1, 'passed': True, 'failure': None, 'scenarios': []}
            with mock.patch.object(CHECK, 'write_json', side_effect=failing_write):
                with self.assertRaises(OSError) as failure:
                    CHECK.export_evidence(root, exported, summary)
            self.assertIs(failure.exception, primary)
            for directory in (root, exported):
                target = directory / 'summary.json'
                self.assertTrue(not target.exists() or json.loads(target.read_text())['passed'] is False)

    def test_export_passing_verdict_follows_complete_artifact_copy(self):
        with tempfile.TemporaryDirectory(prefix='zenity-export-') as temporary:
            base = Path(temporary)
            root, exported = base / 'private', base / 'exported'
            root.mkdir(mode=0o700)
            exported.mkdir(mode=0o700)
            payload = b'qualified diagnostic\n'
            (root / 'trial.log').write_bytes(payload)
            summary = {'schema': 1, 'passed': True, 'failure': None, 'scenarios': []}
            original = CHECK.write_json
            verdicts = []

            def checked_write(path, value):
                if path.name == 'summary.json' and value['passed'] is True:
                    self.assertEqual((exported / 'trial.log').read_bytes(), payload)
                    verdicts.append(path.parent)
                return original(path, value)

            with mock.patch.object(CHECK, 'write_json', side_effect=checked_write):
                CHECK.export_evidence(root, exported, summary)
            self.assertCountEqual(verdicts, [root, exported])
            for directory in (root, exported):
                self.assertIs(json.loads((directory / 'summary.json').read_text())['passed'], True)

    def test_failed_summary_write_cannot_prevent_session_cleanup(self):
        # Exercise main's actual exception/finally route. Admission and graphics
        # are inert; an admitted session still owns a resource when writes fail.
        with tempfile.TemporaryDirectory(prefix='zenity-cleanup-') as temporary:
            root = Path(temporary)
            session = mock.Mock()
            session.env = {}
            events = []
            session.close.side_effect = lambda: events.append('session-closed')
            module = mock.Mock()
            module.Session.return_value = session
            real_write = CHECK.write_json
            real_read = Path.read_text

            def prepare(destination, _shared):
                real_write(destination / 'tools.json', {})

            def write(path, value):
                if path.name == 'summary.json':
                    events.append('summary-write-failed')
                    raise OSError('injected evidence write failure')
                return real_write(path, value)

            def read(path, *args, **kwargs):
                if path == Path('/etc/os-release'):
                    return 'ID=fedora\nVERSION_ID=45\n'
                return real_read(path, *args, **kwargs)

            def run(command, **_kwargs):
                if command == ['rpm', '--eval', '%{_arch}']:
                    return subprocess.CompletedProcess(command, 0, stdout='x86_64\n')
                raise RuntimeError('injected tool failure')

            previous_umask = os.umask(0o077)
            try:
                with mock.patch.object(sys, 'argv', [str(DRIVER)]), \
                        mock.patch.object(CHECK.tempfile, 'mkdtemp', return_value=str(root)), \
                        mock.patch.object(CHECK, 'trial_admissions', return_value={}), \
                        mock.patch.object(CHECK, 'load_module', return_value=module), \
                        mock.patch.object(CHECK, 'source_identity', return_value={}), \
                        mock.patch.object(CHECK, 'prepare_runtime', side_effect=prepare), \
                        mock.patch.object(CHECK, 'write_json', side_effect=write), \
                        mock.patch.object(Path, 'read_text', read), \
                        mock.patch.object(CHECK.shutil, 'which', return_value='/unused/tool'), \
                        mock.patch.object(CHECK.subprocess, 'run', side_effect=run), \
                        redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(CHECK.main(), 1)
            finally:
                os.umask(previous_umask)
            self.assertIn('summary-write-failed', events)
            self.assertIn('session-closed', events)
            self.assertLess(events.index('summary-write-failed'), events.index('session-closed'))
            session.close.assert_called_once_with()


class TerminalVerdictTests(unittest.TestCase):
    """Exercise both real CLI entry points with inert, explicit observations."""

    def run_terminal(self, program, case, candidate=None):
        filename = ('multi-instance-real.py' if program == 'multi' else
                    'zenity-autonomous-qualification.py')
        target = Path(candidate) if candidate else PROJECT / 'tests' / filename
        with tempfile.TemporaryDirectory(prefix='terminal-verdict-') as temporary:
            base = Path(temporary)
            retained = base / 'pre-existing.txt'
            retained.write_text('preserve this independent witness')
            fixture = base / 'fixture'
            if program == 'zenity':
                fixture.mkdir(mode=0o700)
            command = [sys.executable, '-I', '-B', str(Path(__file__).resolve()),
                       '--terminal-proof-worker', program, str(target), case, str(fixture)]
            result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    encoding='utf-8', errors='surrogateescape', timeout=20,
                                    env={'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'LC_ALL': 'C.UTF-8'})
            self.assertEqual(retained.read_text(), 'preserve this independent witness')
            root = fixture / 'private' if program == 'zenity' else fixture
            artifacts = {}
            for path in fixture.rglob('*.json'):
                if '.seed.' in path.name or path.name.endswith('.seed.json'):
                    continue
                # Preserve only the records needed by the independent assertions.
                if (path.name in ('summary.json', 'qualification-errors.json', 'main-return.json') or
                        path.name.endswith(('.before-rescue.json', '.final-before-rescue.json',
                                            '.fault-before-rescue.json', '.after-rescue.json',
                                            '.observer-error.json'))):
                    if path.name == 'main-return.json':
                        self.assertTrue(path == root / path.name, 'Unexpected main return outside its fixture path')
                    self.assertTrue(not path.is_symlink() and path.is_file(),
                                    'Expected a regular fixture artifact')
                    artifacts[path.relative_to(fixture).as_posix()] = json.loads(path.read_text())
            notices = fixture / 'harness-events.json'
            events = json.loads(notices.read_text()) if notices.is_file() else []
            outcome = dict(program=program, returncode=result.returncode, stdout=result.stdout, stderr=result.stderr,
                           artifacts=artifacts, events=events, retained=root.is_dir())
            if case.startswith('checkpoint-worker-'):
                # Observe the coordinator's bounded read on its admitted descriptor.
                captured = bytearray()

                def read_progress(fd, size):
                    if not 0 < size <= CHECK.WorkerFailureTrace.LIMIT + 1 - len(captured):
                        self.fail('Worker progress read exceeds its bound')
                    part = os.read(fd, size)
                    captured.extend(part)
                    return part

                reader_os = SimpleNamespace(**{**vars(os), 'read': read_progress})
                with mock.patch.object(CHECK, 'os', reader_os):
                    progress = CHECK.read_worker_progress(fixture / 'exported', 'a' * 32, 'cancel-ffmpeg')
                outcome['worker_progress'] = progress
                outcome['private_worker_bytes'] = b'fixture-private-value' in captured
                if progress['state'] == 'available':
                    published = [json.loads(line) for line in captured.splitlines()]
                    outcome['worker_records_match'] = (
                        json.dumps(published, sort_keys=True) == json.dumps(progress['records'], sort_keys=True))
            self.assertNotIn('Traceback', result.stderr, result.stderr)
            return outcome

    def test_terminal_worker_output_preserves_unicode_and_raw_path_bytes(self):
        leaf = b'worker-\xc3\xa9-\xff'
        with tempfile.TemporaryDirectory(prefix='terminal-paths-') as temporary:
            directory = Path(temporary) / os.fsdecode(leaf)
            directory.mkdir(mode=0o700)
            with mock.patch.object(tempfile, 'tempdir', str(directory)):
                result = self.run_terminal('zenity', 'startup-watch-refusal')
        self.assert_terminal_verdict(result, False)
        self.assertTrue('worker-\u00e9-\udcff' in result['stdout'],
                        'Worker output did not preserve the path bytes')

    def test_worker_stop_transfers_the_live_startup_child_and_result_once(self):
        for case in ('startup-transfer-register', 'startup-transfer-pop'):
            with self.subTest(case=case):
                outcome = self.run_terminal('zenity', case)
                self.assert_terminal_verdict(outcome, False)
                events = outcome['events']
                selected = [e for e in events if e['kind'] in (
                    'owned-child-ready', 'startup-transfer-stop', 'owned-child-terminate', 'owned-child-wait',
                    'owned-child-kill', 'duplicate-result-release', 'result-used-after-close',
                    'result-directory-released', 'result-closed', 'independent-child-cleanup')]
                self.assertEqual(selected, [
                    dict(kind='owned-child-ready'),
                    dict(kind='startup-transfer-stop', phase=case, child='running'),
                    dict(kind='owned-child-terminate'),
                    dict(kind='owned-child-wait', status=-signal.SIGTERM, timeout=10),
                    dict(kind='result-directory-released', label='success'),
                    dict(kind='result-closed', label='success'),
                    dict(kind='independent-child-cleanup', before=-signal.SIGTERM, after=-signal.SIGTERM),
                ])
                summary = outcome['artifacts']['exported/summary.json']
                self.assertEqual(summary['errors'][0], dict(phase='Scenario qualification failed.', category='InterruptedError'))
                self.assertEqual(summary['scenarios'], [])
                before = outcome['artifacts']['private/success.fault-before-rescue.json']
                after = outcome['artifacts']['private/success.after-rescue.json']
                self.assertEqual(before['child'], dict(state='running', status=None))
                self.assertEqual(after['child'], dict(state='exited', status=-signal.SIGTERM))
                self.assertIs(before['qualifying'], False)
                self.assertIs(after['qualifying'], False)

    def test_failed_watch_construction_stops_only_a_started_sampler_and_preserves_its_fault(self):
        for started, cleanup_fault in ((False, False), (True, False), (True, True)):
            with self.subTest(started=started, cleanup_fault=cleanup_fault):
                entered = threading.Event()
                joining = threading.Event()
                first = OSError(errno.EAGAIN, 'fixture sampler start')
                second = OSError(errno.EIO, 'fixture sampler cleanup')
                created, stops, joins = [], [], []

                def hold(watch):
                    stops.append(watch.stop)
                    entered.set()
                    watch.stop.wait(5)
                    joining.wait(3)

                class RefusingThread(threading.Thread):
                    def start(self):
                        created.append(self)
                        if started:
                            super().start()
                            if not entered.wait(2):
                                raise AssertionError('The owned sampler did not reach its barrier')
                        raise first

                    def join(self, timeout=None):
                        joins.append(timeout)
                        joining.set()
                        super().join(timeout)
                        if cleanup_fault:
                            raise second

                threads = SimpleNamespace(Thread=RefusingThread, Event=threading.Event,
                                          Lock=threading.Lock, local=threading.local)
                try:
                    with mock.patch.object(CHECK, 'threading', threads), mock.patch.object(CHECK.Watch, 'run', hold):
                        with self.assertRaises(OSError) as caught:
                            CHECK.Watch(object(), Path('startup.topology.jsonl'), object())
                    self.assertIs(caught.exception, first)
                    self.assertIs(caught.exception.__cause__, second if cleanup_fault else None)
                    self.assertEqual(len(created), 1)
                    self.assertIs(entered.is_set(), started)
                    self.assertEqual(joins, [10] if started else [])
                    self.assertFalse(created[0].is_alive())
                finally:
                    joining.set()
                    for stop in stops:
                        stop.set()
                    for thread in created:
                        if thread.ident is not None:
                            threading.Thread.join(thread, timeout=3)

    def test_startup_fault_releases_only_the_sampler_that_was_acquired(self):
        for case in ('startup-watch-refusal', 'startup-owner-factory-failure', 'startup-owner-cleanup-failure'):
            with self.subTest(case=case):
                outcome = self.run_terminal('zenity', case)
                self.assert_terminal_verdict(outcome, False)
                events = outcome['events']
                kinds = [entry['kind'] for entry in events]
                returned = case != 'startup-watch-refusal'
                self.assertEqual(kinds.count('owned-child-ready'), 1)
                self.assertEqual(kinds.count('result-directory-released'), 1)
                self.assertEqual([e for e in events if e['kind'] == 'owned-child-wait'],
                                 [dict(kind='owned-child-wait', status=-signal.SIGKILL, timeout=5)])
                self.assertEqual([e for e in events if e['kind'] == 'independent-child-cleanup'],
                                 [dict(kind='independent-child-cleanup', before=-signal.SIGKILL, after=-signal.SIGKILL)])
                if returned:
                    self.assertEqual(kinds.count('startup-sampler-running'), 1)
                    self.assertEqual([e for e in events if e['kind'] == 'owner-factory-refusal'],
                                     [dict(kind='owner-factory-refusal', kind_of_error='MemoryError')])
                    self.assertEqual([e for e in events if e['kind'] == 'startup-sampler-finished'],
                                     [dict(kind='startup-sampler-finished')])
                    self.assertLess(kinds.index('startup-sampler-finished'), kinds.index('result-directory-released'))
                    self.assertEqual([e for e in events if e['kind'] == 'independent-sampler-cleanup'],
                                     [dict(kind='independent-sampler-cleanup', before=False, after=False)])
                    first = dict(phase='Scenario qualification failed.', category='MemoryError')
                else:
                    self.assertEqual([e for e in events if e['kind'] == 'watch-construction-refusal'],
                                     [dict(kind='watch-construction-refusal', errno=errno.EAGAIN)])
                    self.assertNotIn('startup-sampler-running', kinds)
                    first = dict(phase='Scenario qualification failed.', category='BlockingIOError', errno=errno.EAGAIN)
                errors = outcome['artifacts']['exported/summary.json']['errors']
                self.assertEqual(errors[0], first)
                secondary = case == 'startup-owner-cleanup-failure'
                self.assertEqual([e for e in events if e['kind'] == 'sampler-cleanup-refusal'],
                                 [dict(kind='sampler-cleanup-refusal', errno=errno.EIO)] if secondary else [])
                self.assertEqual([e for e in errors if e['phase'] == 'Startup sampler cleanup failed.'],
                                 [dict(phase='Startup sampler cleanup failed.', category='OSError', errno=errno.EIO)]
                                 if secondary else [])
                self.assertEqual(outcome['artifacts']['exported/summary.json']['scenarios'], [])

    def test_worker_stop_keeps_terminal_ownership_and_the_first_observed_failure(self):
        stop = dict(phase='Scenario qualification failed.', category='InterruptedError')
        sample = dict(phase='Terminal process observation failed.', category='InterruptedError')
        result_close = dict(phase='Result witness cleanup failed.', category='OSError', errno=errno.EIO)
        observer_close = dict(phase='Native observer cleanup failed.', category='OSError', errno=errno.EIO)
        cases = (
            ('final-stop-entry', 'entry', [stop]),
            ('final-stop-sample', 'terminal-sample', [sample, dict(phase='Scenario qualification failed.', category='ValueError')]),
            ('final-stop-close', 'result-close', [stop]),
            ('final-stop-directory-close', 'directory-close', [stop]),
            ('final-stop-then-refusal', 'result-close', [stop, result_close]),
            ('final-refusal-then-stop', 'result-close', [observer_close, stop]),
            ('final-refusal-being-recorded', 'recording-result-refusal', [result_close, stop]),
        )
        for case, point, expected in cases:
            with self.subTest(case=case):
                result = self.run_terminal('zenity', case)
                self.assert_terminal_verdict(result, False)
                events = result['events']
                self.assertEqual([row for row in events if row['kind'] == 'launch'],
                                 [dict(kind='launch', label='success')])
                stops = [row for row in events if row['kind'] == 'finalization-stop']
                self.assertEqual(stops, [dict(kind='finalization-stop', point=point, label='success', status=0)])
                self.assertIs(type(stops[0]['status']), int)
                self.assertEqual([row for row in events if row['kind'] == 'result-closed'],
                                 [dict(kind='result-closed', label='success')])
                self.assertEqual([row for row in events if row['kind'] == 'result-directory-released'],
                                 [dict(kind='result-directory-released', label='success')])
                self.assertFalse(any(row['kind'] == 'sample-continued' for row in events))
                self.assertFalse(any(row['kind'] in ('parent-kill', 'parent-rescue') for row in events))
                if result_close in expected or observer_close in expected:
                    owner = 'result' if result_close in expected else 'observer'
                    fault = dict(kind='release-refusal', owner=owner, errno=errno.EIO)
                    refusals = [row for row in events if row['kind'] == 'release-refusal']
                    self.assertEqual(refusals, [fault])
                    self.assertIs(type(refusals[0]['errno']), int)
                    stop_at = next(i for i, row in enumerate(events) if row['kind'] == 'finalization-stop')
                    self.assertEqual(events.index(fault) < stop_at, expected[0] != stop)
                summary = result['artifacts']['exported/summary.json']
                self.assertEqual(summary['errors'], expected)
                for error in summary['errors']:
                    if 'errno' in error:
                        self.assertIs(type(error['errno']), int)
                self.assertEqual(summary['failure'], expected[0]['phase'])
                terminal = result['artifacts']['private/success.final-before-rescue.json']
                self.assertIs(terminal['terminal_populated'], False)
                if point == 'terminal-sample':
                    self.assertIs(terminal['observation_complete'], False)
                    self.assertNotIn('live', terminal)
                else:
                    self.assertEqual((terminal['scope_label'], terminal['live'], terminal['url_in_argv']),
                                     ('success', {}, []))

    def test_startup_close_failure_keeps_the_acquired_child_until_its_status_is_collected(self):
        for case in ('startup-admission-close', 'startup-log-close', 'startup-launch-and-close'):
            with self.subTest(case=case):
                result = self.run_terminal('zenity', case)
                events = result['events']
                kinds = [entry['kind'] for entry in events]
                launched = case != 'startup-launch-and-close'
                admission = case == 'startup-admission-close'
                self.assertEqual([entry['phase'] for entry in events if entry['kind'] == 'close-fault'],
                                 ['admission' if admission else 'log'])
                event = 'launch-returned' if launched else 'launch-refused'
                self.assertEqual(kinds.count(event), 1)
                self.assertLess(kinds.index(event), kinds.index('close-fault'))
                self.assert_terminal_verdict(result, False)
                summary = result['artifacts']['exported/summary.json']
                self.assertEqual(summary['errors'][0], {
                    'phase': 'Scenario qualification failed.',
                    'category': 'OSError' if launched else 'PermissionError',
                    'errno': errno.EIO if launched else errno.EACCES,
                })
                waits = [entry for entry in events if entry['kind'] == 'owned-wait']
                if launched:
                    self.assertEqual(waits, [{'kind': 'owned-wait', 'status': -9, 'bounded': True}])
                    self.assertLess(kinds.index('close-fault'), kinds.index('parent-kill'))
                    self.assertLess(kinds.index('parent-kill'), kinds.index('owned-wait'))
                    for suffix, state in (('fault-before-rescue', 'running'), ('after-rescue', 'exited')):
                        saved = result['artifacts'][f'private/success.{suffix}.json']
                        self.assertIs(saved['qualifying'], False)
                        self.assertEqual(saved['child']['state'], state)
                else:
                    self.assertEqual(waits, [])
                    self.assertNotIn('parent-kill', kinds)

    def test_refused_direct_child_kill_still_waits_and_preserves_the_failure(self):
        for route in ('startup', 'finalize', 'timeout'):
            for ending in ('exit', 'live'):
                with self.subTest(route=route, ending=ending):
                    result = self.run_terminal('zenity', f'kill-refusal-{route}-{ending}')
                    self.assert_terminal_verdict(result, False)
                    events = result['events']
                    kinds = [entry['kind'] for entry in events]
                    injected = 'close-fault' if route == 'startup' else 'window-fault'
                    self.assertEqual(kinds.count(injected), 1)
                    self.assertLess(kinds.index(injected), kinds.index('owned-kill-refused'))
                    attempts = [entry['attempt'] for entry in events if entry['kind'] == 'owned-kill-refused']
                    expected = [1, 2] if route == 'timeout' and ending == 'live' else [1]
                    self.assertEqual(attempts, expected)
                    expected_waits = ([0] if route == 'timeout' else []) + expected
                    timeout = 5 if route == 'startup' else 10
                    waits = [(entry['kill_attempts'], entry['timeout'])
                             for entry in events if entry['kind'] == 'owned-wait-attempt']
                    self.assertEqual(waits, [(attempt, timeout) for attempt in expected_waits])
                    errors = result['artifacts']['exported/summary.json']['errors']
                    self.assertEqual(errors[0], {'phase': 'Scenario qualification failed.',
                                                 'category': 'OSError', 'errno': errno.EIO})
                    refusals = [entry for entry in errors if entry.get('errno') == errno.EPERM]
                    self.assertEqual(len(refusals), len(attempts))
                    for entry in refusals:
                        self.assertEqual(entry['category'], 'PermissionError')
                    for suffix, child in (('fault-before-rescue', dict(state='running', status=None)),
                                          ('after-rescue', dict(state='exited', status=23) if ending == 'exit'
                                           else dict(state='running', status=None))):
                        packet = result['artifacts'][f'private/success.{suffix}.json']
                        self.assertIs(packet['qualifying'], False)
                        self.assertEqual(packet['child'], child)

    def test_terminal_fixture_refuses_to_turn_a_probe_into_termination(self):
        source = DRIVER.read_text(encoding='utf-8')
        call = 'process.send_signal(signal.SIGTERM)'
        self.assertIn(call, source)
        with tempfile.TemporaryDirectory(prefix='terminal-signal-') as temporary:
            target = Path(temporary) / DRIVER.name
            target.write_text(source.replace(call, 'process.send_signal(0)'), encoding='utf-8')
            result = self.run_terminal('zenity', 'clean', target)
        self.assert_terminal_verdict(result, False)
        refusals = [event for event in result['events'] if event['kind'] == 'unsupported-parent-signal']
        self.assertEqual(refusals, [dict(kind='unsupported-parent-signal', label='signal-entry')])
        before = result['artifacts']['private/signal-entry.fault-before-rescue.json']
        self.assertEqual(before['child'], dict(state='running', status=None))

    def test_isolated_worker_first_failure_survives_interrupted_finalization(self):
        label = 'cancel-ffmpeg'
        lines = DRIVER.read_text().splitlines()
        for case, expected in [('checkpoint-worker-completed', 1), ('checkpoint-worker-interrupted', 86)]:
            with self.subTest(case=case):
                result = self.run_terminal('zenity', case)
                self.assertEqual(result['returncode'], expected, result['stderr'])
                self.assertIn('FAIL: Scenario qualification failed.', result['stderr'])
                self.assertFalse(any(line.startswith('PASS:') for line in result['stdout'].splitlines()))
                progress = result['worker_progress']
                self.assertFalse(result['private_worker_bytes'], 'Private value published in the worker journal')
                self.assertEqual(progress['state'], 'available', 'The coordinator refused the worker progress journal')
                self.assertTrue(result['worker_records_match'], 'The coordinator returned different worker records')
                rows = progress['records']
                self.assertTrue(rows, 'The worker did not publish its admitted checkpoint')
                self.assertEqual((rows[0]['label'], rows[0]['campaign'], rows[0]['qualifying']),
                                 (label, 'a' * 32, False))
                first = [r for r in rows if r['event'] == 'first-failure']
                self.assertEqual(len(first), 1)
                self.assertEqual((first[0]['origin'], first[0]['category'], first[0]['errno']),
                                 ('scenario', 'OSError', errno.ENOSPC))
                self.assertTrue(any('Real remux was not reached' in lines[n - 1] for n in first[0]['lines']))
                self.assertNotIn('fixture-private-value', json.dumps(rows) + result['stdout'] + result['stderr'])
                phases = [r['phase'] for r in rows if r['event'] == 'cleanup']
                self.assertEqual(phases[:1], ['finish-observer'], 'Finalization started without a published phase')
                receipts = [r['packet'] for r in rows if r['event'] == 'measurement']
                if case == 'checkpoint-worker-interrupted':
                    self.assertEqual(phases, ['finish-observer'])
                    self.assertEqual(receipts, [])
                    self.assertNotIn('exported/summary.json', result['artifacts'])
                    self.assertIn(dict(kind='interrupt-at-finish', label=label), result['events'])
                else:
                    self.assertEqual(phases[-1], 'export')
                    self.assertEqual([r['phase'] for r in receipts], ['before-rescue', 'after-rescue'])
                    self.assertEqual(receipts[0]['child'], dict(state='running', status=None))
                    self.assertEqual(receipts[1]['child'], dict(state='exited', status=143))
                    self.assertEqual([r['argv_exit_gaps'] for r in rows if r['event'] == 'terminal'], [0])
                    self.assertIs(result['artifacts']['exported/summary.json']['passed'], False)

    def assert_terminal_verdict(self, result, passed):
        self.assertEqual(result['returncode'], 0 if passed else 1,
                         result['stdout'] + result['stderr'])
        lines = result['stdout'].splitlines()
        pass_lines = [line for line in lines if line.startswith('PASS:')]
        if passed:
            self.assertTrue(pass_lines, result['stdout'])
            self.assertNotIn('FAIL', result['stdout'] + result['stderr'])
        else:
            self.assertFalse(pass_lines, 'A provisional PASS escaped a failing qualification')
            self.assertIn('FAIL', result['stdout'] + result['stderr'])
        self.assertTrue(result['retained'], 'Uncertain fixture was removed')
        artifacts = result['artifacts']
        zenity = result['program'] == 'zenity'
        main_key = 'private/main-return.json' if zenity else 'main-return.json'
        self.assertTrue(main_key in artifacts, 'The real main return was not observed at its fixture path')
        returned = artifacts[main_key]['returned']
        self.assertIs(type(returned), int, 'The real main return must be an integer')
        self.assertEqual(returned, result['returncode'], main_key)
        if passed:
            if zenity:
                for name in ('private/summary.json', 'exported/summary.json'):
                    self.assertTrue(name in artifacts, f'A passing qualification must publish {name}')
            else:
                for name in ('qualification-errors.json', 'evidence/qualification-errors.json'):
                    self.assertTrue(artifacts.get(name) == [], f'A passing qualification needs an empty {name}')
        for name, record in artifacts.items():
            if name.endswith('summary.json'):
                self.assertIs(record['passed'], passed, name)

    def check_terminal_return_mutations(self, result, passed, main_key):
        artifacts = result['artifacts'].copy()
        observed = artifacts.pop(main_key)
        artifacts['unrelated/main-return.json'] = observed
        with self.assertRaisesRegex(AssertionError, 'real main return was not observed at its fixture path'):
            self.assert_terminal_verdict(dict(result, artifacts=artifacts), passed)
        del artifacts['unrelated/main-return.json']
        artifacts[main_key] = dict(observed, returned=bool(result['returncode']))
        with self.assertRaisesRegex(AssertionError, 'real main return must be an integer'):
            self.assert_terminal_verdict(dict(result, artifacts=artifacts), passed)

    def test_last_live_sample_is_only_a_hint_after_terminal_observation_fails(self):
        for case in ('stale-live-gone', 'stale-live-rebound'):
            with self.subTest(case=case):
                result = self.run_terminal('zenity', case)
                self.assert_terminal_verdict(result, False)
                events = result['events']
                self.assertEqual([e for e in events if e['kind'] == 'last-live-sample'],
                                 [dict(kind='last-live-sample', label='success')])
                self.assertEqual([e for e in events if e['kind'] == 'terminal-observer-refusal'],
                                 [dict(kind='terminal-observer-refusal', errno=errno.EIO, direct_status=0)] * 2)
                self.assertEqual([e for e in events if e['kind'] == 'last-identity-recheck'],
                                 [dict(kind='last-identity-recheck', present=case == 'stale-live-rebound')])
                self.assertEqual(sum(e['kind'] == 'identity-rescue' for e in events), int(case == 'stale-live-rebound'))
                self.assertFalse(any(e['kind'] in ('parent-kill', 'parent-rescue') for e in events))
                files = result['artifacts']
                expected_errors = [
                    dict(phase='Scenario qualification failed.', category='ValueError'),
                    dict(phase='Terminal process observation failed.', category='ValueError'),
                ]
                if case == 'stale-live-rebound':
                    expected_errors.append(dict(phase='Application cgroup occupied before rescue.'))
                self.assertEqual(files['private/summary.json']['errors'], expected_errors)
                self.assertEqual(files['private/success.final-before-rescue.json'], dict(
                    scope_label='success', observation_complete=False, terminal_populated=case == 'stale-live-rebound'))
                for suffix in ('fault-before-rescue', 'after-rescue'):
                    packet = files[f'private/success.{suffix}.json']
                    self.assertIs(packet['qualifying'], False)
                    self.assertEqual(packet['child'], dict(state='exited', status=0))

    def test_multi_fixture_refuses_a_signal_probe_without_stopping_the_child(self):
        driver = PROJECT / 'tests/multi-instance-real.py'
        original = driver.read_text(encoding='utf-8')
        call = '        truncated[1].send_signal(signal.SIGTERM)'
        self.assertEqual(original.count(call), 1)
        probe = """        try:
            truncated[1].send_signal(0)
        except ValueError as error:
            rejection = dict(label=truncated[0], status=truncated[1].poll(),
                             expected=str(error) == 'The terminal witness models only SIGTERM here')
            try:
                (root / 'harness-events.json').write_text(json.dumps([rejection]))
            except OSError as receipt_error:
                raise error from receipt_error
            raise"""
        with tempfile.TemporaryDirectory(prefix='multi-signal-probe-') as temporary:
            directory = Path(temporary) / 'tests'
            directory.mkdir()
            target = directory / driver.name
            target.write_text(original.replace(call, probe), encoding='utf-8')
            (directory / 'process-observer.py').write_bytes((driver.parent / 'process-observer.py').read_bytes())
            result = self.run_terminal('multi', 'clean', target)
        self.assertEqual(result['events'], [dict(label='truncated-owner', status=None, expected=True)])
        self.assert_terminal_verdict(result, False)

    def test_replaced_window_blocks_the_transfer_action(self):
        result = self.run_terminal('zenity', 'transfer-replaced')
        self.assert_terminal_verdict(result, False)
        self.assertEqual([e for e in result['events'] if e['kind'] in ('replaced', 'unexpected-action')],
                         [dict(kind='replaced', label='cancel-transfer')])
        before = result['artifacts']['private/cancel-transfer.fault-before-rescue.json']
        self.assertEqual(before['child'], dict(state='running', status=None))

    def test_terminal_fixture_refuses_an_unsupported_progress_action(self):
        source = DRIVER.read_text(encoding='utf-8')
        call = "session.progress_action(label, 'cancel', expected_window=window)"
        self.assertEqual(source.count(call), 3)
        with tempfile.TemporaryDirectory(prefix='terminal-action-') as temporary:
            target = Path(temporary) / DRIVER.name
            target.write_text(source.replace(call, call.replace("'cancel'", "'unknown-fixture-action'")), encoding='utf-8')
            result = self.run_terminal('zenity', 'clean', target)
        self.assert_terminal_verdict(result, False)
        refusals = [event for event in result['events'] if event['kind'] == 'unsupported-progress-action']
        self.assertEqual(refusals, [dict(kind='unsupported-progress-action', label='cancel-transfer')])
        before = result['artifacts']['private/cancel-transfer.fault-before-rescue.json']
        self.assertEqual(before['child'], dict(state='running', status=None))

    def test_remux_cancel_keeps_first_fault_and_collects_only_the_owned_child(self):
        outcome = self.run_terminal('zenity', 'remux-cmdline-after-cancel')
        self.assert_terminal_verdict(outcome, False)
        events = outcome['events']
        self.assertEqual([e for e in events if e['kind'] in ('remux-cancel-sent', 'cmdline-refusal', 'passive-child-wait')],
                         [dict(kind='remux-cancel-sent', label='cancel-ffmpeg'),
                          dict(kind='cmdline-refusal', status=None), dict(kind='passive-child-wait', timeout=8)])
        self.assertEqual([e for e in events if e['kind'] == 'recorded-initial-wrapper'],
                         [dict(kind='recorded-initial-wrapper', exact=True)])
        self.assertFalse(any(e['kind'] in ('parent-rescue', 'parent-kill') for e in events))
        files = outcome['artifacts']
        self.assertEqual(files['private/cancel-ffmpeg.fault-before-rescue.json']['child'],
                         dict(state='exited', status=130))
        self.assertIs(files['private/cancel-ffmpeg.final-before-rescue.json']['observation_complete'], False)
        errors = files['private/summary.json']['errors']
        self.assertEqual(errors[0], dict(phase='Scenario qualification failed.', category='ValueError'))
        self.assertIn(dict(phase='URL argument exposure in incomplete observation.'), errors)

    def test_missing_current_remux_prevents_cancel_and_preserves_pre_rescue_status(self):
        label = 'cancel-success-race-00'
        result = self.run_terminal('zenity', 'race-missing-remux')
        events = [e for e in result['events'] if e.get('label') == label]
        self.assertEqual([e for e in events if e['kind'] == 'remux-withheld'],
                         [dict(kind='remux-withheld', label=label)], 'The remux withdrawal was not injected exactly once')
        self.assertEqual([e for e in events if e['kind'] == 'remux-precondition'],
                         [dict(kind='remux-precondition', label=label, admitted=False)],
                         'The driver must reject the missing live remux before cancellation')
        self.assertNotIn('unexpected-progress-action', [e['kind'] for e in events],
                         'The driver attempted cancellation without the live remux')
        self.assert_terminal_verdict(result, False)
        summary = result['artifacts']['private/summary.json']
        self.assertEqual(summary['failure'], 'Scenario qualification failed.')
        before = result['artifacts'][f'private/{label}.fault-before-rescue.json']
        after = result['artifacts'][f'private/{label}.after-rescue.json']
        self.assertEqual((before['qualifying'], before['child']), (False, dict(state='running', status=None)))
        self.assertEqual((after['qualifying'], after['child']), (False, dict(state='exited', status=143)))
        self.assertEqual([e for e in events if e['kind'] == 'parent-rescue'], [dict(kind='parent-rescue', label=label)])
        self.assertLessEqual(before['monotonic_ns'], after['monotonic_ns'])

    def test_invalid_secondary_identity_inventories_preserve_the_native_refusal(self):
        module = load_module('secondary_inventories', PROJECT / 'tests/process-observer.py')
        observer = module.Observer('owned-inventory-fixture')
        observer.leaks = {(42, 1)}
        observer.known = {(44, 2)}
        refused = module.ObservationError(errno.EIO, dict(operation='inventory'), origin='native')
        channel = observer._connection = mock.Mock()
        channel.request.side_effect = [refused, [[42, True]], [[44, 2.0]]]
        with self.assertRaises(module.ObservationError) as error:
            observer.sample()
        self.assertIs(error.exception, refused)
        self.assertIs(observer.error, refused)
        self.assertEqual(observer.leaks, {(42, 1)})
        self.assertEqual(observer.known, {(44, 2)})
        self.assertEqual(len(refused.__notes__), 2)

    def test_missing_recovery_inventory_marks_the_observer_diagnostic_incomplete(self):
        module = load_module('unavailable_recovery_inventory', PROJECT / 'tests/process-observer.py')
        notes = {'URL_FINDINGS': 'Native positive observation inventory unavailable',
                 'KNOWN': 'Native authenticated identity inventory unavailable'}
        for absent in ((), ('URL_FINDINGS',), ('KNOWN',), ('URL_FINDINGS', 'KNOWN')):
            with self.subTest(absent=absent), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                log = CHECK.FailureDiagnostics(root)
                log.register_observer(module)
                observer = module.Observer('owned-recovery', diagnostics=True)
                observer.leaks, observer.known = {(42, 3)}, {(51, 4)}
                primary = module.ObservationError(errno.ENOENT, dict(
                    schema=3, complete=True, errno=errno.ENOENT, operation='group_open', phase='attribution',
                    source='registered', pid=73, tid=73, start=0, task_start=0))
                channel = observer._connection = mock.Mock()
                channel.request.side_effect = [
                    primary, *[module.ObservationError(errno.EPROTO) if verb in absent else [[88, 18]]
                               for verb in ('URL_FINDINGS', 'KNOWN')]]
                with mock.patch.object(CHECK, 'DIAGNOSTICS', log), mock.patch.object(CHECK.threading.Thread, 'start'):
                    watch = CHECK.Watch(observer, root / 'open-folder.topology.jsonl', SimpleNamespace(parent_fd=None))
                with self.assertRaises(module.ObservationError) as caught:
                    watch.sample()
                self.assertIs(caught.exception, primary)
                self.assertIs(watch.error, primary)
                self.assertIs(observer.error, primary)
                self.assertEqual(getattr(primary, '__notes__', []), [notes[verb] for verb in absent])
                self.assertEqual([call.args[0].partition(' ')[0] for call in channel.request.call_args_list],
                                 ['SAMPLE_RESULT', 'URL_FINDINGS', 'KNOWN'])
                self.assertEqual(observer.leaks, {(42, 3)} if 'URL_FINDINGS' in absent else {(42, 3), (88, 18)})
                self.assertEqual(observer.known, {(51, 4)} if 'KNOWN' in absent else {(88, 18)})
                self.assertIs(observer.diagnostics_incomplete, bool(absent))
                summary = log.snapshot()
                self.assertIs(summary['complete'], not absent)
                self.assertEqual(len(summary['events']), 1)
                record = summary['events'][0]
                self.assertEqual(json.loads(log.path.read_text(encoding='ascii')), record)
                self.assertEqual((record['kind'], record['errno'], record['observer_detail']['operation']),
                                 ('initial', errno.ENOENT, 'group_open'))

    def test_registered_group_read_is_optional_scoped_and_public(self):
        module = load_module('registered_group_read_observer', PROJECT / 'tests/process-observer.py')
        candidate = dict(errno=errno.EIO, phase='attribution', source='registered',
                         pid=31073, tid=31073, start=0, task_start=0)
        private = 'forbidden-rank-value'
        public_fields = {'category', 'errno', 'first_sequence', 'kind', 'monotonic_ns', 'observer_detail',
                         'observer_identity_detail', 'operation', 'origin', 'phase', 'scenario', 'sequence',
                         'sites', 'thread'}
        cases = (('historical', None, True), ('initial', 1, True), ('before-pidfd', 2, True),
                 ('after-pidfd', 3, True), ('zero', 0, False), ('too-large', 4, False),
                 ('boolean', True, False), ('float', 1.0, False), ('text', private, False), ('null', None, False))
        for reason in ('missing', 'syntax', 'range', 'negative', 'sentinel'):
            wire = dict(candidate, operation='registered_group_' + reason)
            for label, rank, valid in cases:
                extra = {} if label == 'historical' else {'registered_group_read': rank}
                raw = json.dumps({'error': wire | extra}).encode('ascii') + b'\n' + b'{"ok":[]}\n' * 2
                with self.subTest(reason=reason, case=label), tempfile.TemporaryDirectory() as directory, \
                        io.BytesIO() as writer, io.BytesIO(raw) as reader:
                    observer = module.Observer('fixed', diagnostics=True, identity_diagnostics=True)
                    channel = observer._connection = object.__new__(module._Connection)
                    channel.lock, channel.process = threading.Lock(), SimpleNamespace(stdin=writer, stdout=reader)
                    root = Path(directory)
                    log = CHECK.FailureDiagnostics(root)
                    log.register_observer(module)
                    log.register_identity_observer(module)
                    with mock.patch.object(CHECK, 'DIAGNOSTICS', log), mock.patch.object(threading.Thread, 'start'):
                        watch = CHECK.Watch(observer, root / 'open-folder.topology.jsonl', SimpleNamespace(parent_fd=None))
                    with self.assertRaises(module.ObservationError) as caught:
                        watch.sample()
                    first = caught.exception
                    self.assertIs(first, watch.error)
                    self.assertIs(first, observer.error)
                    self.assertEqual((first.origin, first.errno, first.detail['operation']), ('native', errno.EIO, wire['operation']))
                    self.assertIs(first.registered_group_read_incomplete, not valid)
                    request = b'SAMPLE_RESULT ' + os.fsencode(PROJECT / 'src/download-video.sh').hex().encode('ascii')
                    self.assertEqual(writer.getvalue().splitlines(), [request, b'URL_FINDINGS', b'KNOWN'])
                    summary = log.snapshot()
                    self.assertIs(summary['complete'], valid)
                    (saved,) = summary['events']
                    self.assertEqual((saved['kind'], saved['errno']), ('initial', errno.EIO))
                    persisted = json.loads(log.path.read_text(encoding='ascii'))
                    self.assertTrue(saved == persisted
                                    and json.dumps(saved, sort_keys=True) == json.dumps(persisted, sort_keys=True),
                                    'The public failure journal and summary differ')
                    fields = public_fields | ({'registered_group_read'} if valid and extra else set())
                    self.assertTrue(set(saved) == fields, 'Unexpected public failure fields')
                    for site in saved['sites']:
                        self.assertTrue(set(site) == {'site', 'line'}, 'Unexpected public traceback fields')
                    public = dict(schema=3, complete=True, errno=errno.EIO, phase='attribution',
                                  source='registered', operation=wire['operation'])
                    self.assertTrue(saved['observer_detail'] == public, 'Unexpected public primary diagnostic')
                    self.assertTrue(saved['observer_identity_detail'] == dict(public, group=None, task=None),
                                    'Unexpected public identity diagnostic')
                    self.assertFalse(private in json.dumps(saved), 'Private diagnostic text reached the public event')
                    if valid and extra:
                        self.assertTrue(type(saved['registered_group_read']) is int and saved['registered_group_read'] == rank,
                                        'Unexpected public registered group rank')
        for command, op in (('STAT 31073', 'registered_group_sentinel'), ('SNAPSHOT', 'snapshot_group_sentinel'),
                            ('SAMPLE', 'stat')):
            with self.subTest(command=command, op=op), self.assertRaises(module.ObservationError) as caught:
                details = dict(candidate, operation=op, registered_group_read=1)
                if command == 'SNAPSHOT':
                    details.update(phase='query', source='unknown')
                module._Connection._reply(json.dumps({'error': details}).encode('ascii') + b'\n',
                                          stat=command.startswith('STAT'), snapshot=command == 'SNAPSHOT', sample_command=command)
            self.assertIsNone(caught.exception.registered_group_read)
            self.assertEqual(caught.exception.errno, errno.EIO)
            self.assertEqual(caught.exception.origin, 'native' if command == 'SAMPLE' else 'protocol')
            self.assertIs(caught.exception.registered_group_read_incomplete, command == 'SAMPLE')

    def test_native_membership_refusal_preserves_primary_and_checked_cleanup(self):
        module = load_module('failed_membership_observer', PROJECT / 'tests/process-observer.py')
        minimal = dict(errno=errno.EIO, operation='members_zero', phase='query', source='unknown',
                       pid=0, tid=0, start=0, task_start=0)
        pinned = dict(minimal, phase='attribution', source='registered', pid=83, tid=83, start=17, task_start=17)
        missing = dict(pinned, errno=errno.ENOENT, operation='group_open', start=0, task_start=0)
        initial = dict(stage='enumerate', operation='members_zero', errno=errno.EIO, read_close_failed=False,
                       release_errno=None, both_releases_failed=False)
        release = dict(initial, stage='confirm-bound', read_close_failed=True,
                       release_errno=errno.EBADF, both_releases_failed=True)
        repeated = dict(initial, stage='confirm-missing', errno=errno.EACCES, operation='members_open')
        private = 'forbidden-private-membership-value'
        cases = (
            (minimal, initial, True), (pinned, release, True), (missing, repeated, True),
            (missing, dict(repeated, extra=private), False), (missing, dict(repeated, operation=private), False),
            (missing, dict(repeated, read_close_failed=True), False), (missing, dict(repeated, errno=False), False),
            (pinned, dict(release, release_errno=True), False), (pinned, dict(release, both_releases_failed=1), False),
            (pinned, dict(release, release_errno=None), False), (minimal, dict(initial, errno=errno.EINVAL), False),
            (minimal, dict(initial, release_errno=errno.EIO), False), (missing, dict(repeated, stage='confirm-bound'), False),
            (dict(missing, start=4, task_start=4), repeated, False), (dict(minimal, pid=83), initial, False),
        )
        for index, (wire, metadata, complete) in enumerate(cases, 1):
            with self.subTest(case=index):
                raw = json.dumps({'error': dict(wire, membership_read=metadata)}).encode('ascii') + b'\n'
                with self.assertRaises(module.ObservationError) as parsed:
                    module._Connection._reply(raw, sample_command='SAMPLE')
                first = parsed.exception
                self.assertTrue((first.origin, first.errno, first.detail['operation']) ==
                                ('native', wire['errno'], wire['operation']), 'Unexpected primary membership refusal')
                self.assertTrue(first.membership_incomplete is (not complete), 'Unexpected membership completeness')
                self.assertTrue(json.dumps(first.membership_read, sort_keys=True) ==
                                json.dumps(metadata if complete else None, sort_keys=True),
                                'Unexpected parsed membership detail')
                observer = module.Observer('fixed', diagnostics=True)
                channel = observer._connection = mock.Mock()
                channel.request.side_effect = [first, [[91, 13]], []]
                with self.assertRaises(module.ObservationError) as caught:
                    observer.sample()
                self.assertIs(caught.exception, first)
                self.assertIs(observer.error, first)
                self.assertEqual(channel.request.call_args_list, [mock.call('SAMPLE'), mock.call('URL_FINDINGS'), mock.call('KNOWN')])
                self.assertEqual(observer.leaks, {(91, 13)})
                self.assertTrue(observer.diagnostics_incomplete is (not complete),
                                'Unexpected aggregate membership completeness')
                with tempfile.TemporaryDirectory() as directory:
                    log = CHECK.FailureDiagnostics(Path(directory))
                    log.register_observer(module)
                    log.capture('open-folder', 'sampling', 'observer-sample', first, observer_source=observer)
                    snapshot = log.snapshot()
                    self.assertTrue(snapshot['complete'] is complete, 'Unexpected membership snapshot completeness')
                    self.assertEqual(len(snapshot['events']), 1, 'Expected one captured observation failure')
                    saved, = snapshot['events']
                    persisted = json.loads(log.path.read_text(encoding='ascii'), object_pairs_hook=unique_diagnostic_fields)
                    self.assertTrue(json.dumps(saved, sort_keys=True) == json.dumps(persisted, sort_keys=True),
                                    'Persisted event differs from the captured failure')
                    self.assertTrue(saved['observer_detail']['operation'] == wire['operation'],
                                    'Unexpected public membership operation')
                    self.assertTrue('pid' not in saved['observer_detail'] and private not in json.dumps(saved),
                                    'Public membership event disclosed private data')
                    if complete:
                        self.assertTrue(json.dumps(saved['membership_read'], sort_keys=True) ==
                                        json.dumps(metadata, sort_keys=True), 'Unexpected public membership detail')
                    else:
                        self.assertTrue('membership_read' not in saved, 'Incomplete membership detail was published')
        with self.assertRaises(module.ObservationError) as historical:
            module._Connection._reply(json.dumps({'error': minimal}).encode('ascii') + b'\n', sample_command='SAMPLE')
        self.assertTrue((historical.exception.origin, historical.exception.errno) == ('native', errno.EIO),
                        'Unexpected historical membership refusal')
        self.assertTrue(historical.exception.membership_read is None, 'Unexpected historical membership detail')
        with self.assertRaises(module.ObservationError) as outside:
            raw = json.dumps({'error': dict(minimal, membership_read=initial)}).encode('ascii') + b'\n'
            module._Connection._reply(raw, sample_command='SNAPSHOT')
        self.assertTrue((outside.exception.origin, outside.exception.errno) == ('protocol', errno.EIO)
                        and outside.exception.detail is None, 'Unexpected out-of-command membership refusal')

    def test_incomplete_native_detail_remains_visible_after_watch_sample_refuses(self):
        module = load_module('incomplete_cmdline_detail', PROJECT / 'tests/process-observer.py')
        observer = module.Observer('own-fixture', diagnostics=True)
        refused = module.ObservationError(errno.ESRCH, dict(schema=3, complete=True, errno=errno.ESRCH,
            operation='cmdline_read', phase='sample', source='registered', pid=83, tid=83, start=4, task_start=4))
        channel = observer._connection = mock.Mock()
        channel.request.side_effect = [refused, module.ObservationError(errno.EPROTO), [], []]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            diagnostics = CHECK.FailureDiagnostics(root)
            diagnostics.register_observer(module)
            with mock.patch.object(CHECK, 'DIAGNOSTICS', diagnostics), mock.patch.object(CHECK.threading.Thread, 'start'):
                watch = CHECK.Watch(observer, root / 'open-folder.topology.jsonl', SimpleNamespace(parent_fd=None))
            with self.assertRaises(module.ObservationError) as caught:
                watch.sample()
            self.assertIs(caught.exception, refused)
            self.assertIs(watch.error, refused)
            self.assertIs(observer.error, refused)
            self.assertIs(observer.diagnostics_incomplete, True)
            verbs = [call.args[0].partition(' ')[0] for call in channel.request.call_args_list]
            self.assertEqual(verbs, ['SAMPLE_RESULT', 'CMDLINE_FAILURE', 'URL_FINDINGS', 'KNOWN'])
            summary = diagnostics.snapshot()
            self.assertIs(summary['complete'], False)
            self.assertEqual(len(summary['events']), 1)
            record = summary['events'][0]
            self.assertEqual(json.loads(diagnostics.path.read_text(encoding='ascii')), record)
            self.assertEqual((record['kind'], record['errno'], record['observer_detail']['operation']),
                             ('initial', errno.ESRCH, 'cmdline_read'))
            self.assertNotIn('cmdline_read', record)

    def test_positive_native_finding_survives_a_refused_sample(self):
        module = load_module('partial_cmdline_observer', PROJECT / 'tests/process-observer.py')
        observer = module.Observer('fixed-fixture', diagnostics=True)
        refused = module.ObservationError(3, dict(schema=3, complete=True, operation='cmdline_read',
                                                  phase='sample', source='registered', errno=3,
                                                  pid=70000, tid=70000, start=41, task_start=41))
        metadata = dict(attempt=2, prefix_bytes=128, task='leader', pidfd='hung_up',
                        sampled_state='S', sampled_exiting=True)
        channel = observer._connection = mock.Mock()
        channel.request.side_effect = [refused, metadata, [[70000, 41]], []]
        with self.assertRaises(module.ObservationError) as caught:
            observer.sample()
        self.assertIs(caught.exception, refused)
        self.assertEqual(channel.request.call_args_list, [mock.call('SAMPLE'), mock.call('CMDLINE_FAILURE'),
                                                         mock.call('URL_FINDINGS'), mock.call('KNOWN')])
        self.assertEqual(refused.cmdline_read, metadata)
        with tempfile.TemporaryDirectory() as directory:
            log = CHECK.FailureDiagnostics(Path(directory))
            log.register_observer(module)
            log.capture('success', 'sampling', 'observer-sample', refused, observer_source=observer)
            saved = log.snapshot()
            self.assertTrue(saved['complete'])
            self.assertEqual(saved['events'][0]['cmdline_read'], metadata)
            self.assertEqual(json.loads(log.path.read_text())['cmdline_read'], metadata)
            self.assertNotIn('pid', saved['events'][0]['observer_detail'])
        for changes in (dict(attempt=1), dict(raw='private'), dict(prefix_bytes=1 << 24),
                        dict(attempt=False), dict(task='unknown'), dict(pidfd='clean'),
                        dict(sampled_state='private'), dict(sampled_state=''), dict(sampled_state=None),
                        dict(sampled_exiting=1), dict(sampled_exiting=None)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                module.copy_cmdline_read(dict(metadata, **changes))
        historical = {key: metadata[key] for key in ('attempt', 'prefix_bytes', 'task', 'pidfd')}
        self.assertEqual(module.copy_cmdline_read(historical), historical)
        for only, value in (('sampled_state', 'S'), ('sampled_exiting', False)):
            with self.subTest(only=only), self.assertRaises(ValueError):
                module.copy_cmdline_read(dict(historical, **{only: value}))
        self.assertEqual(observer.leaks, {(70000, 41)})
        self.assertFalse(observer.known)
        with self.assertRaises(module.ObservationError) as repeated:
            observer.sample()
        self.assertIs(repeated.exception, refused)

    def test_saved_result_flags_preserve_their_json_boolean_type(self):
        for case, label, field, number in (('saved-publication-number', 'cancel-ffmpeg', 'result_published', 0),
                                           ('saved-discovery-number', 'success', 'result_discovered', 1)):
            with self.subTest(case=case):
                outcome = self.run_terminal('zenity', case)
                saved = outcome['artifacts'][f'private/{label}.final-before-rescue.json']
                self.assertIs(type(saved[field]), int)
                self.assertEqual(saved[field], number)
                summary = outcome['artifacts']['private/summary.json']
                row = next(item for item in summary['scenarios'] if item['label'] == label)
                self.assertIs(row[field], bool(number))
                self.assertEqual(len(summary['scenarios']), 18)
                self.assertEqual([event for event in outcome['events'] if event['kind'] == 'saved-result-refusal'],
                                 [dict(kind='saved-result-refusal', expected=True)])
                self.assert_terminal_verdict(outcome, False)
                self.assertEqual(summary['errors'][0], dict(phase='Scenario qualification failed.', category='ValueError'))

    def test_zenity_complete_program_terminal_matrix(self):
        url = {'phase': 'Terminal URL argument exposure.'}
        live = {'phase': 'Live process residue before rescue.'}
        scenario = {'phase': 'Scenario qualification failed.', 'category': 'ValueError'}
        write = {'phase': 'Cleanup evidence write failed.', 'category': 'OSError', 'errno': errno.EIO}
        compound_failures = {
            'url-and-cleanup': [url, scenario, {'phase': 'Fixture server cleanup failed.',
                                                'category': 'OSError', 'errno': errno.EIO}],
            'url-and-systemexit-cleanup': [url, scenario, {'phase': 'Fixture server cleanup failed.',
                                                           'category': 'SystemExit'}],
            'earlier-and-cleanup': [scenario, {'phase': 'Fixture session cleanup failed.',
                                               'category': 'OSError', 'errno': errno.EIO}],
            'final-url-write': [url, write, scenario],
            'final-live-write': [live, write, scenario],
        }
        for case in ('clean', 'final-live', 'final-url', 'earlier-url', 'eacces', 'eio',
                     'missing', 'empty', 'null-fields', 'invalid-identity', 'identity-error',
                     'export-error', 'export-final-write', 'cleanup-error', 'url-and-cleanup',
                     'earlier-and-cleanup', 'final-url-write', 'final-live-write',
                     'systemexit-observation', 'url-and-systemexit-cleanup', 'second-trial-eio', 'partial-url-esrch'):
            with self.subTest(case=case):
                result = self.run_terminal('zenity', case)
                self.assert_terminal_verdict(result, case == 'clean')
                if case in ('clean', 'final-url'):
                    self.check_terminal_return_mutations(result, case == 'clean', 'private/main-return.json')
                summary = result['artifacts']['private/summary.json']
                if case in ('final-live', 'eio', 'clean'):
                    name = 'private/success.fault-before-rescue.json'
                    if case == 'clean':
                        self.assertNotIn(name, result['artifacts'])
                    else:
                        packet = result['artifacts'][name]
                        self.assertEqual((packet['qualifying'], packet['phase'], packet['result']),
                                         (False, 'before-rescue', 'unknown'))
                        if case == 'final-live':
                            after = result['artifacts']['private/success.after-rescue.json']
                            self.assertEqual((after['qualifying'], after['phase']), (False, 'after-rescue'))
                expected = (18 if case in ('clean', 'export-error', 'export-final-write', 'cleanup-error')
                            else 2 if case == 'second-trial-eio' else 1)
                self.assertEqual(len(summary['scenarios']), expected)
                self.assertEqual(sum(event['kind'] == 'result-closed' for event in result['events']), expected)
                if case == 'partial-url-esrch':
                    saved = result['artifacts']['private/success.final-before-rescue.json']
                    self.assertIs(saved['observation_complete'], False)
                    self.assertNotIn('live', saved)
                    self.assertEqual(saved['url_in_argv'], [[70000, 41]])
                    self.assertIn('URL argument exposure in incomplete observation.',
                                  [row['phase'] for row in summary['errors']])
                if case == 'second-trial-eio':
                    saved = result['artifacts']['private/success.final-before-rescue.json']
                    self.assertEqual((saved['scope_label'], saved['live'], saved['terminal_populated']),
                                     ('success', {}, False))
                    self.assertIs(result['artifacts']['private/error.final-before-rescue.json']
                                  ['observation_complete'], False)
                if case == 'final-url':
                    final = result['artifacts']['private/success.final-before-rescue.json']
                    self.assertEqual(final['url_in_argv'], [[70000, 41]])
                    self.assertEqual(final['live'], {})
                if case in ('missing', 'empty', 'null-fields', 'invalid-identity'):
                    final = result['artifacts']['private/success.final-before-rescue.json']
                    self.assertIs(final.get('observation_complete'), False)
                if case in compound_failures:
                    expected_errors = compound_failures[case]
                    primary = expected_errors[0]['phase']
                    self.assertTrue(summary['failure'] == primary, 'First failure does not match the injected cause')
                    self.assertTrue(summary['errors'][0]['phase'] == primary, 'First reported phase was lost')
                    phases = {row['phase'] for row in expected_errors}
                    recorded = [row for row in summary['errors'] if row['phase'] in phases]
                    self.assertTrue(recorded == expected_errors, 'Known failures were lost, reordered or misattributed')
                    for row in recorded:
                        if 'errno' in row:
                            self.assertIs(type(row['errno']), int)

    def test_multi_worker_has_a_private_home_without_a_passwd_entry(self):
        fixtures = load_module('terminal_proof_fixtures', PROJECT / 'tests/terminal-proof-fixtures.py')
        with tempfile.TemporaryDirectory() as temporary, mock.patch.dict(os.environ):
            root = Path(temporary) / 'fixture'
            probe = Path(temporary) / 'home.py'
            probe.write_text("from pathlib import Path\n"
                             "raise SystemExit(str(Path.home()))\n", encoding='utf-8')
            os.environ.pop('HOME', None)
            with mock.patch('pwd.getpwuid', side_effect=KeyError), self.assertRaises(SystemExit) as done:
                fixtures.run_multi(probe, 'clean', root)
            self.assertEqual(done.exception.code, str(root.resolve()))
            self.assertNotIn('HOME', os.environ)

    def test_multi_worker_restores_its_callers_arguments_and_environment(self):
        fixtures = load_module('terminal_proof_fixtures', PROJECT / 'tests/terminal-proof-fixtures.py')
        source = PROJECT / 'tests/multi-instance-real.py'
        def trace_hook(_frame, _event, _arg):
            return None
        def profile_hook(_frame, _event, _arg):
            return None

        with tempfile.TemporaryDirectory() as temporary:
            error_source = Path(temporary) / 'raise.py'
            error_source.write_text("raise RuntimeError('entry failure')\n")
            for target, error in ((source, SystemExit), (error_source, RuntimeError)):
                with self.subTest(target=target.name):
                    root = Path(temporary) / target.stem
                    args = ['--terminal-proof-worker', 'multi', str(target), 'clean', str(root)]
                    worker_argv = [__file__, *args]
                    original_env = os.environ.copy()
                    original_dir = Path.cwd()
                    caller_trace = sys.gettrace()
                    caller_profile = sys.getprofile()
                    try:
                        sys.settrace(trace_hook)
                        sys.setprofile(profile_hook)
                        with mock.patch.object(sys, 'argv', worker_argv), redirect_stdout(io.StringIO()):
                            with self.assertRaises(error) as done:
                                fixtures.run_multi(target, 'clean', root)
                            if error is SystemExit:
                                self.assertEqual(done.exception.code, 0)
                            else:
                                self.assertEqual(str(done.exception), 'entry failure')
                            self.assertIs(sys.argv, worker_argv)
                            self.assertEqual(sys.argv[1:], args)
                        self.assertIs(sys.gettrace(), trace_hook)
                        self.assertIs(sys.getprofile(), profile_hook)
                    finally:
                        sys.setprofile(caller_profile)
                        sys.settrace(caller_trace)
                    self.assertTrue(os.environ == original_env, 'Worker environment changed')
                    self.assertEqual(Path.cwd(), original_dir)

    def test_multi_rescue_binds_then_revalidates_each_pidfd(self):
        driver = load_module('multi_rescue', PROJECT / 'tests/multi-instance-real.py')
        pid, start, handle = 810000, 111, 777
        cases = (
            ('same', ['open', 'identity', 'signal', 'close'], []),
            ('reused', ['open', 'identity', 'close'], [('rescue-identity-changed', None)]),
            ('gone-on-open', ['open'], []),
            ('gone-on-check', ['open', 'identity', 'close'], []),
            ('gone-on-signal', ['open', 'identity', 'signal', 'close'], []),
            ('denied-on-open', ['open'], [('descendant-rescue', errno.EACCES)]),
            ('identity-error', ['open', 'identity', 'close'], [('descendant-rescue', errno.EIO)]),
            ('delivery-and-close-error', ['open', 'identity', 'signal', 'close'],
             [('descendant-rescue', errno.EPERM), ('descendant-rescue-close', errno.EIO)]),
            ('close-error', ['open', 'identity', 'signal', 'close'], [('descendant-rescue-close', errno.EIO)]),
        )
        row = dict(start=start, state='S', parent=1, group=pid, session=pid)
        state = dict(monotonic_ns=1, live={str(pid): row}, zombies=[], url_in_argv=[])
        for case, expected_calls, expected_errors in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                calls = []
                def open_target(target):
                    calls.append(('open', target))
                    if case == 'gone-on-open':
                        raise ProcessLookupError(errno.ESRCH, 'gone')
                    if case == 'denied-on-open':
                        raise PermissionError(errno.EACCES, 'denied')
                    return handle

                def lookup(target):
                    calls.append(('identity', target))
                    if case == 'identity-error':
                        raise OSError(errno.EIO, 'read')
                    if case == 'gone-on-check':
                        return None
                    return dict(row, start=start + (case == 'reused'))

                def send(descriptor, number):
                    calls.append(('signal', descriptor, number))
                    if case == 'gone-on-signal':
                        raise ProcessLookupError(errno.ESRCH, 'gone')
                    if case == 'delivery-and-close-error':
                        raise PermissionError(errno.EPERM, 'send')

                def close(descriptor):
                    calls.append(('close', descriptor))
                    if case in ('delivery-and-close-error', 'close-error'):
                        raise OSError(errno.EIO, 'close')

                effects = mock.Mock(spec=os)
                effects.pidfd_open.side_effect = open_target
                effects.close.side_effect = close
                effects.kill.side_effect = AssertionError('numeric signaling is forbidden')
                signals = mock.Mock(spec=signal)
                signals.SIGKILL = signal.SIGKILL
                signals.pidfd_send_signal.side_effect = send
                child, observer, server = mock.Mock(), mock.Mock(), mock.Mock()
                child.poll.return_value = 0
                observer.sample.return_value = state
                failures = []
                with (mock.patch.object(driver, 'os', effects), mock.patch.object(driver, 'signal', signals),
                      mock.patch.object(driver.observer_module, 'current_process', lookup),
                      mock.patch.object(driver.observer_module, 'close_utilities')):
                    driver.finalize_fixture(root, root, [('trial', child, observer, None)],
                                            {}, server, None, [], failures)
                self.assertEqual(calls, [dict(open=('open', pid), identity=('identity', pid),
                                               signal=('signal', handle, signal.SIGKILL), close=('close', handle))[name]
                                         for name in expected_calls])
                effects.kill.assert_not_called()
                self.assertEqual([(v['phase'], v.get('errno')) for v in failures],
                                 [('terminal-live', None), *expected_errors])
                observer.close.assert_called_once_with()
                server.server_close.assert_called_once_with()

    def test_multi_launch_owns_process_before_a_setup_failure(self):
        cases = {'launch-observer-error': (errno.EMFILE, 0),
                 'launch-log-error': (errno.EIO, 1),
                 'launch-popen-and-log-error': (errno.EACCES, 0),
                 'launch-register-error': (errno.ENOSPC, 1),
                 'launch-register-and-log-error': (errno.ENOSPC, 1)}
        for case, (number, launches) in cases.items():
            with self.subTest(case=case):
                result = self.run_terminal('multi', case)
                proof = result['artifacts']['main-return.json']['launch_observations']
                self.assertEqual(proof['faults'], {'launch-observer-error': ['observer'],
                                                   'launch-log-error': ['log'],
                                                   'launch-popen-and-log-error': ['popen', 'log'],
                                                   'launch-register-error': ['register'],
                                                   'launch-register-and-log-error': ['register', 'log']}[case],
                                 'The selected admission failure was not reached')
                for counter in ('started', 'active', 'direct_rescues'):
                    self.assertTrue(type(proof[counter]) is int, f'Expected an integer launch counter: {counter}')
                self.assertEqual(proof['started'], launches, 'A child was started before the observer could be created')
                self.assertEqual(proof['active'], 0, 'The unregistered fixture child survived finalization')
                self.assertEqual(proof['direct_rescues'], launches, 'The owner failed to rescue its direct child')
                self.assertTrue(proof['log_fd_released'] is True, 'Missing log_fd_released confirmation')
                self.assert_terminal_verdict(result, False)
                primary = result['artifacts']['qualification-errors.json'][0]
                self.assertEqual((primary['phase'], primary['errno']), ('scenario', number))
                self.assertTrue(proof['primary_identity'] is True, 'Missing primary_identity confirmation')
                self.assertTrue(proof['secondary_close_identity'] is case.endswith('-and-log-error'),
                                'Unexpected secondary_close_identity verdict')
                errors = result['artifacts']['qualification-errors.json']
                secondary = [row for row in errors if row['phase'] == 'launch-log-close']
                if case.endswith('-and-log-error'):
                    expected_close = dict(phase='launch-log-close', label='cycle0-A',
                                          category='operating-system-error', errno=errno.EIO)
                    self.assertEqual(secondary, [expected_close], 'The secondary launch-log failure was lost')
                    self.assertEqual(errors[1], expected_close)
                else:
                    self.assertEqual(secondary, [])
                if case.startswith('launch-register'):
                    phases = [row['phase'] for row in result['artifacts']['qualification-errors.json']]
                    self.assertIn('terminal-observation', phases)
                    self.assertIn('terminal-parent', phases)
                    self.assertNotIn('cycle0-A.final-before-rescue.json', result['artifacts'])


    def test_multi_complete_program_terminal_matrix(self):
        for case in ('clean', 'final-live', 'final-url', 'previous-url', 'eacces', 'eio',
                     'missing', 'empty', 'identity-mismatch', 'initial-error',
                     'export-error', 'cleanup-error', 'previous-incomplete',
                     'initial-and-cleanup', 'final-live-write', 'systemexit-observation',
                     'url-and-systemexit-cleanup'):
            with self.subTest(case=case):
                result = self.run_terminal('multi', case)
                self.assert_terminal_verdict(result, case == 'clean')
                if case in ('clean', 'final-url'):
                    self.check_terminal_return_mutations(result, case == 'clean', 'main-return.json')
                failures = result['artifacts']['qualification-errors.json']
                if case == 'clean':
                    self.assertEqual(failures, [])
                else:
                    expected = {
                        'final-live': 'terminal-live', 'final-url': 'terminal-url',
                        'previous-url': 'scenario', 'previous-incomplete': 'scenario',
                        'eacces': 'terminal-observation', 'eio': 'terminal-observation',
                        'missing': 'terminal-observation', 'empty': 'terminal-observation',
                        'identity-mismatch': 'terminal-live', 'initial-error': 'scenario',
                        'export-error': 'evidence-export', 'cleanup-error': 'server-shutdown',
                        'initial-and-cleanup': 'scenario', 'final-live-write': 'terminal-live',
                        'systemexit-observation': 'terminal-observation',
                        'url-and-systemexit-cleanup': 'terminal-url',
                    }[case]
                    self.assertTrue(failures, case)
                    self.assertEqual(failures[0]['phase'], expected)
                if case == 'initial-and-cleanup':
                    self.assertEqual([row['phase'] for row in failures], ['scenario', 'server-shutdown'])
                if case == 'final-live-write':
                    self.assertEqual([row['phase'] for row in failures][:2],
                                     ['terminal-live', 'terminal-evidence'])
                if case == 'url-and-systemexit-cleanup':
                    self.assertEqual([row['phase'] for row in failures][:2],
                                     ['terminal-url', 'server-shutdown'])
                if case == 'identity-mismatch':
                    self.assertIn('rescue-identity-changed', [row['phase'] for row in failures])
                if case == 'final-url':
                    final = result['artifacts']['cycle0-A.final-before-rescue.json']
                    self.assertEqual(final['url_in_argv'], [[810000, 111]])
                if case == 'clean':
                    finals = [name for name in result['artifacts']
                              if name.endswith('.final-before-rescue.json') and not name.startswith('evidence/')]
                    self.assertGreaterEqual(len(finals), 20)

    def test_terminal_verdict_mutations_are_detected_by_the_relevant_oracle(self):
        original = DRIVER.read_text(encoding='utf-8')
        changes = (
            ('omit-live', "live_residue = (state is not None and bool(state['live'])) or process.poll() is None",
             'live_residue = process.poll() is None', 'final-live', 'returncode'),
            ('omit-url', "if state is not None and state['url_in_argv']:",
             'if False:', 'final-url', 'returncode'),
            ('error-as-success', "record_failure('Terminal process observation failed.', error)",
             'pass', 'eacces', 'returncode'),
            ('omit-observation', 'observed = watch.finish()',
             'observed = watch.last', 'final-url', 'returncode'),
            ('miss-system-exit', "except BaseException as error:\n            record_failure('Fixture server cleanup failed.', error)",
             "except Exception as error:\n            record_failure('Fixture server cleanup failed.', error)",
             'url-and-systemexit-cleanup', 'returncode'),
            ('force-zero', 'return 0 if passed else 1', 'return 0', 'final-url', 'returncode'),
            ('missing-as-empty', 'observed = watch.finish()',
             "observed = watch.finish() or dict(monotonic_ns=1, live={}, zombies=[], url_in_argv=[])",
             'missing', 'returncode'),
            ('cleanup-rehabilitates', '    if passed:\n        for row in rows:',
             '    passed = True\n    if passed:\n        for row in rows:', 'earlier-url', 'returncode'),
            ('early-pass', '            finalize_trial(label, process, watch)',
             "            print('PASS: premature fixture verdict', flush=True)\n            finalize_trial(label, process, watch)",
             'final-url', 'message'),
        )
        for name, before, after, case, oracle in changes:
            with self.subTest(mutation=name), tempfile.TemporaryDirectory(prefix='terminal-mutant-') as temporary:
                self.assertEqual(original.count(before), 1, name)
                mutant = original.replace(before, after)
                compile(mutant, '<terminal-mutant>', 'exec')
                target = Path(temporary) / DRIVER.name
                target.write_text(mutant, encoding='utf-8')
                result = self.run_terminal('zenity', case, target)
                if name in ('omit-live', 'omit-url', 'error-as-success', 'missing-as-empty'):
                    # The missing local veto is caught by the independently reread saved evidence.
                    self.assertEqual(result['returncode'], 1)
                    self.assertEqual(result['artifacts']['private/summary.json']['failure'],
                                     'Scenario qualification failed.')
                    self.assert_terminal_verdict(result, False)
                    continue
                if oracle == 'returncode':
                    self.assertEqual(result['returncode'], 0,
                                     'Mutation did not reach its intended false-success path: ' +
                                     result['stdout'] + result['stderr'])
                else:
                    self.assertEqual(result['returncode'], 1)
                    self.assertIn('PASS: premature fixture verdict', result['stdout'])
                with self.assertRaises(AssertionError):
                    self.assert_terminal_verdict(result, False)


    def test_multi_mutations_preserve_the_real_exit_status_oracle(self):
        driver = PROJECT / 'tests/multi-instance-real.py'
        original = driver.read_text(encoding='utf-8')
        observed = "            state = terminal_observation(obs.sample())\n        except BaseException as error:"
        changes = (
            ('omit-live', "            if state['live']:\n                qualification_failure(failures, 'terminal-live', label)",
             '            if False:\n                pass', 'final-live', 'returncode'),
            ('omit-url', "            if state['url_in_argv']:\n                qualification_failure(failures, 'terminal-url', label)",
             '            if False:\n                pass', 'final-url', 'returncode'),
            ('error-as-success', "            qualification_failure(failures, 'terminal-observation', label, error)",
             '            pass', 'eacces', 'returncode'),
            ('omit-observation', observed,
             "            state = dict(monotonic_ns=1, live={}, zombies=[], url_in_argv=[])\n"
             '        except BaseException as error:', 'final-url', 'returncode'),
            ('miss-system-exit', "except BaseException as error:\n            qualification_failure(failures, 'terminal-observation', label, error)",
             "except Exception as error:\n            qualification_failure(failures, 'terminal-observation', label, error)",
             'systemexit-observation', 'returncode'),
            ('force-zero', '        sys.exit(main())', '        main()\n        sys.exit(0)',
             'final-url', 'returncode'),
            ('missing-as-empty', observed,
             "            state = terminal_observation(obs.sample() or dict(monotonic_ns=1, live={}, zombies=[], url_in_argv=[]))\n"
             '        except BaseException as error:', 'missing', 'returncode'),
            ('cleanup-rehabilitates', '    if succeeded and not failures:',
             '    failures.clear()\n    if succeeded and not failures:', 'eacces', 'returncode'),
            ('early-pass', '        succeeded = True\n    except BaseException as error:',
             "        succeeded = True\n        print('PASS: premature fixture verdict', flush=True)\n"
             '    except BaseException as error:', 'final-url', 'message'),
        )
        for name, before, after, case, oracle in changes:
            with self.subTest(mutation=name), tempfile.TemporaryDirectory(prefix='terminal-mutant-') as temporary:
                self.assertEqual(original.count(before), 1, name)
                mutant = original.replace(before, after)
                compile(mutant, '<terminal-mutant>', 'exec')
                directory = Path(temporary) / 'tests'
                directory.mkdir()
                target = directory / driver.name
                target.write_text(mutant, encoding='utf-8')
                (directory / 'process-observer.py').write_bytes((PROJECT / 'tests/process-observer.py').read_bytes())
                result = self.run_terminal('multi', case, target)
                if name == 'force-zero':
                    receipt = result['artifacts'].get('main-return.json')
                    self.assertTrue(isinstance(receipt, dict) and type(receipt.get('returned')) is int
                                    and receipt['returned'] == 1,
                                    'The fixture lost the failing main return before the forced zero')
                    failures = result['artifacts'].get('qualification-errors.json')
                    expected = {'phase': 'terminal-url', 'label': 'cycle0-A'}
                    self.assertTrue(isinstance(failures, list) and expected in failures,
                                    'The forced zero missed the terminal URL refusal')
                if oracle == 'returncode':
                    self.assertEqual(result['returncode'], 0,
                                     'Mutation did not reach its intended false-success path: ' +
                                     result['stdout'] + result['stderr'])
                else:
                    self.assertEqual(result['returncode'], 1)
                    self.assertIn('PASS: premature fixture verdict', result['stdout'])
                with self.assertRaises(AssertionError):
                    self.assert_terminal_verdict(result, False)


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--native-admission-case':
        group, case = sys.argv[2:]
        if group not in NATIVE_ADMISSION_CASES or case not in NATIVE_ADMISSION_CASES[group]:
            raise ValueError('Unknown native admission fixture case')
        fixture = IsolatedCampaignTests()
        if group == 'receive':
            fixture.exercise_native_admission_receive(case)
        else:
            fixture.exercise_native_admission_close(case)
        print(f'{group}/{case}')
    elif len(sys.argv) == 6 and sys.argv[1] == '--terminal-proof-worker':
        fixtures = load_module('terminal_proof_fixtures', PROJECT / 'tests/terminal-proof-fixtures.py')
        program, target, case, workspace = sys.argv[2:]
        if program == 'multi':
            fixtures.run_multi(Path(target), case, Path(workspace))
        elif program == 'zenity':
            fixtures.run_zenity(Path(target), case, Path(workspace), evidence, event)
        else:
            raise ValueError('Unknown synthetic terminal witness')
    else:
        unittest.main()
