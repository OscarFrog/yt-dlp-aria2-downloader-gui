# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui tests/terminal-proof-fixtures.py.

Provide inert dependency models for the qualification CLIs' terminal verdicts.
The real main functions, assertions, exports, and entry points are exercised;
these synthetic observations do not qualify Linux, media tools, or GUI events.
"""

import copy
import errno
import hashlib
import json
import os
from pathlib import Path
import runpy
import select
import shutil
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest import mock


def run_zenity(target, case, workspace, scenario_evidence, window_event):
    """Run the unchanged CLI with inert tools and explicit observer samples.

    These witnesses exercise verdict composition, not Linux, media, or GUI
    behavior. Validators, main, export, and the actual CLI exit remain real.
    """
    import types
    from contextlib import contextmanager, nullcontext

    root = workspace / 'private'
    root.mkdir(mode=0o700)
    exported = workspace / 'exported'
    notices = []
    current = {'label': None}
    processes = {}
    active = set()
    snapshot = {'start': 41, 'state': 'S', 'parent': 100, 'group': 100, 'session': 100}
    kill_refusal = case.startswith('kill-refusal-')
    stale_live = case in ('stale-live-gone', 'stale-live-rebound')
    remux_fault = case == 'remux-cmdline-after-cancel'
    startup_transfer = case in ('startup-transfer-register', 'startup-transfer-pop',
                                'startup-watch-refusal', 'startup-owner-factory-failure', 'startup-owner-cleanup-failure')
    child = None
    sampler = None
    sampler_stop = threading.Event() if case in ('startup-owner-factory-failure', 'startup-owner-cleanup-failure') else None
    startup_refusal = case.startswith('kill-refusal-startup-')
    startup_close = startup_refusal or case in ('startup-log-close', 'startup-admission-close', 'startup-launch-and-close')
    real_read = Path.read_text
    real_write_json = None
    real_export = None
    worker_interrupt = None
    close_owned_result = None
    native_watch_class = None
    stop_sent = False
    finalizer_stop = case in ('final-stop-entry', 'final-stop-sample', 'final-stop-close',
                              'final-stop-directory-close', 'final-stop-then-refusal', 'final-refusal-then-stop',
                              'final-refusal-being-recorded')

    def note(kind, **details):
        notices.append(dict(kind=kind, **details))
        (workspace / 'harness-events.json').write_text(json.dumps(notices))

    def interrupt_finalization(point):
        nonlocal stop_sent
        process = processes['success']
        if (stop_sent or process.returncode != 0 or current['label'] != 'success' or
                worker_interrupt is None or signal.getsignal(signal.SIGTERM) is not worker_interrupt):
            raise AssertionError('Finalization signal lacks a completed trial or its own worker handler')
        stop_sent = True
        note('finalization-stop', point=point, label=process.label, status=process.returncode)
        signal.raise_signal(signal.SIGTERM)

    def owned_child():
        if child is None:
            raise AssertionError('The fixture has not acquired its private child')
        return child

    def label_row(label):
        if label.startswith('cancel-success-race-'):
            side = 'before-publication' if int(label.rsplit('-', 1)[1]) < 5 else 'after-publication'
            return scenario_evidence('cancel-success-race', label, side)
        return scenario_evidence(label)

    def events_for(label):
        rows = copy.deepcopy(label_row(label)['events'])
        if label.startswith('cancel-success-race-') and int(label.rsplit('-', 1)[1]) >= 5:
            rows.append(window_event('race-publication-barrier', 3_400_000_000))
        for row in rows:
            if 'screenshot' in row:
                row['screenshot_sha256'] = hashlib.sha256(b'pixels').hexdigest()
        return rows

    class Process:
        def __init__(self, _args, **kwargs):
            env = kwargs['env']
            self.label = env['FIXTURE_LABEL']
            self.env = env
            self.pid = 1000 + len(processes)
            self.returncode = None
            self.cancelled = False
            self.kill_attempts = 0
            self.row = label_row(self.label)
            processes[self.label] = self
            current['label'] = self.label
            active.add(self.label)
            (root / 'window-101-1.ppm').write_bytes(b'pixels')
            if 'FIXTURE_SLOW_REMUX' in env:
                Path(env['FIXTURE_SLOW_REMUX']).write_text('70000')
            note('launch', label=self.label)

        def released(self):
            return current['gates'][self.label].is_set()

        def publish_if_expected(self):
            if self.row['output_present'] and self.released():
                Path(self.env['FIXTURE_EXPECTED_FINAL']).write_bytes(b'media')

        def poll(self):
            if startup_transfer:
                self.returncode = owned_child().poll()
                return self.returncode
            if startup_close or kill_refusal:
                return self.returncode
            self.publish_if_expected()
            scenario = self.env['FIXTURE_SCENARIO']
            if self.returncode is not None:
                return self.returncode
            if scenario == 'error':
                self.returncode = 3
            elif scenario in ('success', 'new-download', 'open-folder') and self.released():
                self.returncode = 0
            return self.returncode

        def send_signal(self, number):
            if number != signal.SIGTERM:
                note('unsupported-parent-signal', label=self.label)
                raise ValueError('The terminal witness models only SIGTERM here')
            self.returncode = 143
            note('parent-signal', label=self.label)

        def terminate(self):
            if startup_transfer:
                owned_child().terminate()
                note('owned-child-terminate')
                return
            if kill_refusal:
                note('owned-term-attempt')
                if case.startswith('kill-refusal-finalize-'):
                    raise PermissionError(errno.EACCES, 'fixture terminate')
                return
            self.returncode = 143
            note('parent-rescue', label=self.label)

        def kill(self):
            if startup_transfer:
                owned_child().kill()
                note('owned-child-kill')
                return
            if kill_refusal:
                self.kill_attempts += 1
                note('owned-kill-refused', attempt=self.kill_attempts)
                raise PermissionError(errno.EPERM, 'fixture kill')
            self.returncode = -9
            note('parent-kill', label=self.label)

        def wait(self, timeout=None):
            if startup_transfer:
                self.returncode = owned_child().wait(timeout=timeout)
                note('owned-child-wait', status=self.returncode, timeout=timeout)
                return self.returncode
            if kill_refusal:
                note('owned-wait-attempt', kill_attempts=self.kill_attempts, timeout=timeout)
                if self.kill_attempts and case.endswith('-exit'):
                    self.returncode = 23
                    return self.returncode
                raise subprocess.TimeoutExpired('fixture', timeout)
            if remux_fault and self.label == 'cancel-ffmpeg' and self.cancelled and self.returncode is None:
                note('passive-child-wait', timeout=timeout)
                self.returncode = 130
            if startup_close:
                note('owned-wait', status=self.returncode, bounded=timeout is not None and 0 < timeout <= 5)
            status = self.poll()
            if status is None:
                raise AssertionError('Synthetic parent remains active at wait')
            return status

    class Session:
        def __init__(self, _root):
            self.env = {}

        def wait_window(self, _label, _kind):
            if kill_refusal and not startup_refusal and _label == 'success' and _kind == 'progress':
                note('window-fault')
                raise OSError(errno.EIO, 'fixture progress')
            return 101

        def mapped_windows(self):
            label = current['label']
            if label is None:
                return []
            process = processes[label]
            if process.returncode is None and not process.cancelled and label in active:
                if case == 'transfer-replaced' and label == 'cancel-transfer':
                    if current.get('checked_original'):
                        note('replaced', label=label)
                        return [{'title': f'qualification:{label}:progress', 'window': 102}]
                    current['checked_original'] = True
                return [{'title': f'qualification:{label}:progress', 'window': 101}]
            if label == 'open-folder' and not (root / (label + '.viewer-release')).exists():
                return [{'title': 'output 100% $ é'}]
            if label.startswith('cancel-success-race-') and not process.cancelled:
                return [{'title': f'qualification:{label}:progress'}]
            return []

        def progress_action(self, label, action, *, expected_window):
            if expected_window != 101:
                raise AssertionError('The driver did not bind the progress window')
            if case == 'transfer-replaced':
                note('unexpected-action', label=label)
            if action != 'cancel':
                note('unsupported-progress-action', label=label)
                raise ValueError('The terminal witness models only progress cancellation')
            if case == 'race-missing-remux' and label == 'cancel-success-race-00':
                note('unexpected-progress-action', label=label)
            process = processes[label]
            process.cancelled = True
            if remux_fault and label == 'cancel-ffmpeg':
                note('remux-cancel-sent', label=label)
            else:
                process.returncode = process.row['status']

        def close(self):
            note('session-closed')
            if case in ('cleanup-error', 'earlier-and-cleanup'):
                raise OSError(errno.EIO, 'synthetic cleanup failure')

    class Result:
        def __init__(self, final, _observer):
            self.final = final
            self.label = current['label']
            if finalizer_stop or startup_transfer:
                self.parent_fd = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
                current['result_directory_fd'] = self.parent_fd

        def refresh(self):
            if startup_transfer:
                if self.parent_fd is None:
                    note('result-used-after-close')
                    raise OSError(errno.EBADF, 'fixture result already closed')
                os.fstat(self.parent_fd)
                return dict(result_discovered=False, result_published=False)
            row = processes[self.label].row
            if row['output_present']:
                self.final.write_bytes(b'media')
            return dict(result_discovered=row['result_discovered'],
                        result_published=row['result_published'])

        def close(self):
            if case in ('final-stop-close', 'final-stop-then-refusal', 'final-refusal-then-stop'):
                interrupt_finalization('result-close')
            if finalizer_stop or startup_transfer:
                handle = self.parent_fd
                if handle is None:
                    note('duplicate-result-release')
                    return
                if close_owned_result is None:
                    raise AssertionError('The real result-directory release was not installed')
                close_owned_result(self)
                try:
                    os.fstat(handle)
                except OSError as error:
                    if error.errno != errno.EBADF or self.parent_fd is not None:
                        raise
                else:
                    raise AssertionError('The real result directory descriptor remained open')
                note('result-directory-released', label=self.label)
            note('result-closed', label=self.label)
            if case in ('final-stop-then-refusal', 'final-refusal-being-recorded'):
                note('release-refusal', owner='result', errno=errno.EIO)
                raise OSError(errno.EIO, 'fixture result close')

    class Watch:
        def __init__(self, observer, path, result):
            nonlocal sampler
            self.observer = observer
            self.label = current['label']
            self.result = result
            self.path = path
            self.error = None
            self.last = None
            self.finished = 0
            if case == 'startup-watch-refusal':
                note('watch-construction-refusal', errno=errno.EAGAIN)
                raise OSError(errno.EAGAIN, 'fixture thread rejected at construction')
            if sampler_stop is not None:
                def sample_until_stopped():
                    if sampler_stop.wait(8):
                        note('startup-sampler-finished')

                sampler = threading.Thread(target=sample_until_stopped, daemon=True)
                self.stop = sampler_stop
                self.thread = sampler
                sampler.start()
                if not sampler.is_alive():
                    raise AssertionError('The owned sampler was not running')
                note('startup-sampler-running')

        def sample(self):
            label = self.label
            assert current['label'] == label, "Retired watcher observed another trial"
            process = processes[label]
            live = {}
            scenario = process.env['FIXTURE_SCENARIO']
            if (scenario in ('cancel-ffmpeg', 'cancel-success-race') and
                    not process.cancelled and process.row['status'] != 0):
                live['70000'] = dict(snapshot)
            if case == 'race-missing-remux' and label == 'cancel-success-race-00' and self.finished == 0:
                del live['70000']
                note('remux-withheld', label=label)
            if label == 'open-folder' and not (root / (label + '.viewer-release')).exists():
                live['70000'] = dict(snapshot)
            value = dict(monotonic_ns=6_000_000_000, live=live, zombies=[], url_in_argv=[], argv_exit_gaps=0)
            value.update(self.result.refresh())
            self.last = value
            return copy.deepcopy(value)

        def stop_after_failed_start(self):
            if native_watch_class is None:
                raise AssertionError('The real sampler release was not installed')
            native_watch_class.stop_after_failed_start(self)
            if case == 'startup-owner-cleanup-failure':
                note('sampler-cleanup-refusal', errno=errno.EIO)
                raise OSError(errno.EIO, 'fixture sampler cleanup')

        def result_state(self):
            return self.result.refresh()

        def result_after_fault(self):
            note('fault-result-read', label=self.label)
            return 'unknown'

        def check(self):
            if remux_fault and self.label == 'cancel-ffmpeg' and processes[self.label].cancelled:
                if self.error is None:
                    self.error = ProcessLookupError(errno.ESRCH, 'fixture cmdline read')
                    self.error.origin = 'native'
                    self.error.detail = dict(complete=True, errno=errno.ESRCH, operation='cmdline_read',
                                             phase='sample', source='registered')
                    self.observer.error = self.error
                    self.observer.leaks = {(70000, 41)}
                    note('cmdline-refusal', status=processes[self.label].poll())
                wrapper = ValueError('Continuous process observation failed')
                current.setdefault('first_remux_wrapper', (wrapper, self.error))
                raise wrapper from self.error
            if stale_live and self.label == 'success' and self.last is None:
                assert processes[self.label].poll() is None
                previous = self.sample()
                previous['live']['70000'] = dict(snapshot)
                self.last = previous
                note('last-live-sample', label=self.label)
            if self.error:
                raise OSError(errno.EACCES, 'synthetic attributed observation error')

        def finish(self):
            if remux_fault and self.error is not None:
                self.check()
            if sampler_stop is not None and sampler is not None:
                raise AssertionError('A partial startup cannot request a qualifying final sample')
            if stale_live and self.label == 'success':
                assert self.last is not None and self.last['live'] == {'70000': snapshot}
                status = processes[self.label].poll()
                assert status == 0
                current['last_member_alive'] = case == 'stale-live-rebound'
                self.error = OSError(errno.EIO, 'synthetic terminal observation')
                note('terminal-observer-refusal', errno=self.error.errno, direct_status=status)
                raise ValueError('Continuous process observation failed') from self.error
            if case == 'final-stop-sample' and self.finished == 1:
                interrupt_finalization('terminal-sample')
                note('sample-continued')
            if case == 'checkpoint-worker-interrupted':
                assert self.label == 'cancel-ffmpeg'
                note('interrupt-at-finish', label=self.label)
                os._exit(86)
            self.finished += 1
            value = self.sample()
            value['live'] = {}
            label = self.label
            if label == 'error' and case == 'second-trial-eio' and self.finished == 2:
                raise OSError(errno.EIO, 'synthetic second trial refusal')
            first = label == 'success'
            note('finish', label=label, number=self.finished)
            if first and self.finished == 1 and case in ('earlier-url', 'earlier-and-cleanup'):
                value['url_in_argv'] = [(70000, 41)]
            if first and self.finished > 1:
                if case == 'partial-url-esrch':
                    self.observer.leaks = {(70000, 41)}
                    raise OSError(errno.ESRCH, 'incomplete command-line read')
                if case == 'systemexit-observation':
                    raise SystemExit(0)
                if case in ('eacces', 'eio', 'identity-error'):
                    number = {'eio': errno.EIO, 'eacces': errno.EACCES, 'identity-error': errno.ESRCH}[case]
                    self.error = 'ObservationError'
                    raise OSError(number, 'synthetic attributed observation error')
                if case == 'missing':
                    return None
                if case == 'empty':
                    return {}
                if case == 'null-fields':
                    value['live'] = value['url_in_argv'] = None
                if case in ('final-url', 'url-and-cleanup', 'final-url-write', 'url-and-systemexit-cleanup'):
                    value['url_in_argv'] = [(70000, 41)]
                if case in ('final-live', 'invalid-identity', 'final-live-write'):
                    value['live'] = {'70000': dict(snapshot)}
                    if case == 'invalid-identity':
                        value['live']['70000']['start'] = 'wrong'
            self.last = copy.deepcopy(value)
            return value

    class Server:
        def __init__(self, *_args, **_kwargs):
            self.server_port = 19000

        def serve_forever(self):
            raise AssertionError('No network server may execute in a terminal witness')

        def shutdown(self):
            note('server-shutdown')
            if case == 'url-and-systemexit-cleanup':
                raise SystemExit(0)
            if case == 'url-and-cleanup':
                raise OSError(errno.EIO, 'synthetic cleanup failure')

        def server_close(self):
            note('server-closed')

    class Thread:
        def __init__(self, *_args, **_kwargs):
            pass

        def start(self):
            note('inert-server-thread')

    class Gate:
        def __init__(self):
            self.value = False

        def set(self):
            self.value = True
            if current['label'] in processes and 'gates' in current:
                processes[current['label']].publish_if_expected()

        def is_set(self):
            return self.value

    @contextmanager
    def startup_resource(manager, phase):
        try:
            with manager as resource:
                yield resource
        finally:
            if (case == 'startup-' + phase + '-close' or
                    ((case == 'startup-launch-and-close' or startup_refusal) and phase == 'log')):
                note('close-fault', phase=phase)
                raise OSError(errno.EIO, 'fixture close')

    real_open = Path.open

    def startup_open(path, *args, **kwargs):
        stream = real_open(path, *args, **kwargs)
        if path == root / 'private-diagnostics' / 'success.raw' and args == ('wb',):
            return startup_resource(stream, 'log')
        return stream

    def admissions(labels, _resources):
        handles = {label: nullcontext(label) for label in labels}
        if startup_close:
            handles['success'] = startup_resource(handles['success'], 'admission')
        return handles

    def read(path, *args, **kwargs):
        if path == Path('/etc/os-release'):
            return 'ID=fedora\nVERSION_ID=45\n'
        if str(path).startswith('/proc/'):
            if str(path) == '/proc/70000/comm':
                return 'ffmpeg\n'
            raise AssertionError('Unexpected procfs read in a terminal witness')
        return real_read(path, *args, **kwargs)

    def install(frame):
        nonlocal real_write_json, real_export, worker_interrupt, close_owned_result, native_watch_class
        namespace = frame.f_globals
        worker_interrupt = namespace['qualification_interrupt']
        native_watch_class = namespace['Watch']
        close_owned_result = namespace['ResultWitness'].close
        real_write_json = namespace['write_json']
        real_export = namespace['export_evidence']

        def prepare(destination, _environment):
            real_write_json(destination / 'tools.json', {})

        def handler(_routes, selected, _events):
            nonlocal active
            active = selected
            return object

        def run(_args, **_kwargs):
            if _args == ['rpm', '--eval', '%{_arch}']:
                return subprocess.CompletedProcess(_args, 0, stdout='x86_64\n', stderr='')
            return subprocess.CompletedProcess(_args, 0, stdout='synthetic tool 1\n', stderr='')

        def close_observer():
            if case == 'final-refusal-then-stop':
                note('release-refusal', owner='observer', errno=errno.EIO)
                raise OSError(errno.EIO, 'fixture observer close')

        def load(name, _filename):
            if name == 'autonomous_observer':
                return types.SimpleNamespace(Observer=lambda _token: types.SimpleNamespace(close=close_observer,
                                             use_leaf=lambda label: None, child=lambda proc: None),
                                             observer_binary=lambda: None, close_utilities=lambda: None,
                                             process_row=lambda _path: dict(snapshot))
            return types.SimpleNamespace(Session=Session)

        final_write_failed = False

        def checked_write(path, value):
            nonlocal final_write_failed
            if case in ('final-url-write', 'final-live-write') and path.name == 'success.final-before-rescue.json':
                raise OSError(errno.EIO, 'synthetic terminal evidence failure')
            if case == 'saved-publication-number' and path.name == 'cancel-ffmpeg.final-before-rescue.json':
                value = dict(value, result_published=0)
            if case == 'saved-discovery-number' and path.name == 'success.final-before-rescue.json':
                value = dict(value, result_discovered=1)
            result = real_write_json(path, value)
            if (case == 'export-final-write' and path == exported / 'summary.json' and
                    isinstance(value, dict) and value.get('passed') is True and not final_write_failed):
                final_write_failed = True
                raise OSError(errno.EIO, 'synthetic final verdict write failure')
            return result

        def export(source, destination, summary):
            note('export', passed=summary['passed'])
            if case == 'export-error':
                raise OSError(errno.EIO, 'synthetic export failure')
            return real_export(source, destination, summary)

        def sleep(_seconds):
            raise AssertionError('Synthetic fixture failed to satisfy its bounded predicate')

        # Save the real main's local gate map when the first wait is reached;
        # this is fixture state, not a change to control flow or the verdict.
        original_wait = namespace['wait_until']

        def wait(predicate, message, watch=None, timeout=20):
            if case.startswith('checkpoint-worker-') and message == 'Real remux was not reached':
                assert current['label'] == 'cancel-ffmpeg'
                raise OSError(errno.ENOSPC, 'fixture-private-value')
            caller = sys._getframe(1)
            current['gates'] = caller.f_locals['gates']
            return original_wait(predicate, message, watch, timeout)

        def monotonic_ns():
            # The injected events share a per-trial clock with the coordinator.
            # Advancing to exit depends on the synthetic child actually stopping.
            process = processes.get(current['label'])
            if process is None:
                # The isolated worker journals admission before its child exists.
                return 1 if case.startswith('checkpoint-worker-') else 0
            if remux_fault and process.label == 'cancel-ffmpeg' and process.cancelled:
                return 7_000_000_000  # The response was recorded at 5.2 s, and the original deadline is 15 s.
            return process.row['closure_ns'] if process.returncode is None else process.row['exit_ns']

        def events(_path, label, complete=False):
            rows = events_for(label)
            if case == 'race-missing-remux' and label == 'cancel-success-race-00' and not processes[label].cancelled:
                rows = [row for row in rows if row.get('event') not in ('input-action', 'dialog-result', 'race-attempt')]
            return rows

        if case == 'race-missing-remux':
            original_require = namespace['require']
            def require_for_race(value, reason):
                if current['label'] == 'cancel-success-race-00' and reason == 'Pre-publication race missed live unconfirmed remux':
                    note('remux-precondition', label=current['label'], admitted=bool(value))
                return original_require(value, reason)
            namespace['require'] = require_for_race

        def which(name):
            return '/synthetic/' + name

        def close(handle):
            if case == 'final-stop-directory-close' and handle == current.get('result_directory_fd') and not stop_sent:
                interrupt_finalization('directory-close')
            if handle != 70000:
                os.close(handle)

        def rescue_pidfd(pid):
            if stale_live:
                assert pid == 70000
                note('last-identity-recheck', present=current['last_member_alive'])
                if not current['last_member_alive']:
                    raise ProcessLookupError(errno.ESRCH, 'synthetic vanished identity')
            return 70000

        def rescue_signal(handle, number):
            if stale_live:
                assert handle == 70000 and number == signal.SIGKILL and current['last_member_alive']
                current['last_member_alive'] = False
            note('identity-rescue')

        def launch_fixture(env, _log, label):
            nonlocal child
            assert label == env['FIXTURE_LABEL']
            previous = current['label']
            if previous is not None:
                assert any(event == dict(kind='result-closed', label=previous) for event in notices)
                saved = json.loads((root / (previous + '.final-before-rescue.json')).read_bytes())
                if case == 'second-trial-eio':
                    assert saved['scope_label'] == previous
            if case == 'startup-launch-and-close':
                note('launch-refused')
                raise PermissionError(errno.EACCES, 'fixture launch')
            process = Process([], env=env)
            if startup_transfer:
                child = subprocess.Popen(
                    [sys.executable, '-IB', '-c',
                     "import os, select; os.write(1, b'R'); select.select([0], [], [], 8)"],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C.UTF-8'})
                ready = child.stdout
                if ready is None or not select.select([ready], [], [], 3)[0] or os.read(ready.fileno(), 1) != b'R':
                    raise AssertionError('The owned child did not reach its bounded readiness barrier')
                note('owned-child-ready')
            if startup_close:
                note('launch-returned')
            return process

        namespace.update(
            trial_admissions=admissions,
            launch_gui=launch_fixture,
            application_leaf_populated=lambda _label: current.get('last_member_alive', False),
            source_identity=lambda: {'source': 'synthetic fixture'},
            prepare_runtime=prepare, load_module=load,
            ResultWitness=Result, Watch=Watch, read_events=events,
            decoded_hash=lambda _path, _ffmpeg: 'media-digest',
            make_media_handler=handler, wait_until=wait, export_evidence=export,
            write_json=checked_write,
            tempfile=types.SimpleNamespace(mkdtemp=lambda **_kwargs: str(root)),
            subprocess=types.SimpleNamespace(Popen=Process, run=run, STDOUT=subprocess.STDOUT,
                                            CalledProcessError=subprocess.CalledProcessError,
                                            TimeoutExpired=subprocess.TimeoutExpired),
            shutil=types.SimpleNamespace(which=which, copyfileobj=shutil.copyfileobj),
            http=types.SimpleNamespace(server=types.SimpleNamespace(ThreadingHTTPServer=Server)),
            threading=types.SimpleNamespace(Thread=Thread, Event=Gate),
            time=types.SimpleNamespace(monotonic=time.monotonic, monotonic_ns=monotonic_ns,
                                       sleep=sleep),
            os=types.SimpleNamespace(**{**vars(os), 'environ': {'PATH': '/usr/bin:/bin'},
                                       'pidfd_open': rescue_pidfd, 'close': close}),
            signal=types.SimpleNamespace(**{**vars(signal), 'pidfd_send_signal': rescue_signal}),
        )

        if case.startswith('checkpoint-worker-'):
            # The inert worker admission models PID 1, the campaign and the held cgroup leaf.
            namespace['os'].getpid = lambda: 1
            namespace['leaf_identity'] = lambda _label: dict(device=1, members=2, events=3)

    def trace(frame, what, _arg):
        if what == 'call' and frame.f_code.co_name == 'main' and Path(frame.f_code.co_filename) == target:
            install(frame)
            sys.settrace(None)
        return trace

    def returned(frame, what, value):
        if (case in ('saved-publication-number', 'saved-discovery-number') and what == 'call'
                and frame.f_code.co_qualname == 'main.<locals>.record_failure'
                and Path(frame.f_code.co_filename) == target and frame.f_locals['phase'] == 'Scenario qualification failed.'):
            error = frame.f_locals['error']
            note('saved-result-refusal', expected=type(error) is ValueError and
                 error.args == ('Invalid saved terminal evidence',))
        if (remux_fault and what == 'call' and frame.f_code.co_qualname == 'main.<locals>.record_failure'
                and Path(frame.f_code.co_filename) == target and frame.f_locals['phase'] == 'Scenario qualification failed.'):
            first, cause = current['first_remux_wrapper']
            error = frame.f_locals['error']
            note('recorded-initial-wrapper', exact=error is first and error.__cause__ is cause)
        if what == 'return' and frame.f_code.co_name == 'main' and Path(frame.f_code.co_filename) == target:
            (root / 'main-return.json').write_text(json.dumps({'returned': value}))

    def interrupt_entry(code, _offset):
        if stop_sent or Path(code.co_filename) != target:
            return
        if case == 'final-stop-entry' and code.co_qualname == 'main.<locals>.finalize_trial':
            interrupt_finalization('entry')
        if case == 'final-refusal-being-recorded' and code.co_qualname == 'main.<locals>.record_failure':
            caller = sys._getframe(1)
            error = caller.f_locals['error']
            if (caller.f_locals['phase'] == 'Result witness cleanup failed.' and
                    isinstance(error, OSError) and error.errno == errno.EIO and sys.exception() is error):
                interrupt_finalization('recording-result-refusal')

    def interrupt_startup(code, _offset, func, first_argument):
        nonlocal stop_sent
        if stop_sent or code.co_qualname != 'main' or Path(code.co_filename) != target:
            return
        frame = sys._getframe(1)
        if case in ('startup-transfer-register', 'startup-owner-factory-failure', 'startup-owner-cleanup-failure'):
            if (func is not frame.f_globals['partial'] or
                    getattr(first_argument, '__qualname__', '') != 'main.<locals>.finalize_trial'):
                return
        else:
            stack = frame.f_locals.get('starting')
            if (stack is None or getattr(func, '__name__', '') != 'pop_all' or
                    (first_argument is not stack and getattr(func, '__self__', None) is not stack)):
                return
        owned = frame.f_locals['process']
        if (child is None or child.poll() is not None or owned is not processes['success'] or
                worker_interrupt is None or signal.getsignal(signal.SIGTERM) is not worker_interrupt):
            raise AssertionError('Startup signal requires its own live child and worker')
        stop_sent = True
        if case in ('startup-owner-factory-failure', 'startup-owner-cleanup-failure'):
            note('owner-factory-refusal', kind_of_error='MemoryError')
            raise MemoryError('fixture owner allocation')
        note('startup-transfer-stop', phase=case, child='running')
        signal.raise_signal(signal.SIGTERM)

    # The target's entry point is executed verbatim. SystemExit propagates to
    # this child interpreter; the parent observes its real returncode.
    sys.argv = [str(target), '--evidence-dir', str(exported)]
    if case.startswith('checkpoint-worker-'):
        sys.argv.extend(['--isolated-trial', 'cancel-ffmpeg', '--campaign-id', 'a' * 32])
    with mock.patch.object(Path, 'read_text', read), (
            mock.patch.object(Path, 'open', startup_open) if startup_close else nullcontext()):
        monitored = (startup_transfer and case != 'startup-watch-refusal') or case in (
            'final-stop-entry', 'final-refusal-being-recorded')
        if monitored:
            monitor = sys.monitoring
            slot = monitor.PROFILER_ID
            monitor.use_tool_id(slot, 'terminal-owner-transfer')
            event = monitor.events.CALL if startup_transfer else monitor.events.PY_START
            monitor.register_callback(slot, event, interrupt_startup if startup_transfer else interrupt_entry)
            monitor.set_events(slot, event)
        sys.settrace(trace)
        sys.setprofile(returned)
        try:
            runpy.run_path(str(target), run_name='__main__')
        finally:
            sys.settrace(None)
            sys.setprofile(None)
            if monitored:
                monitor.set_events(slot, 0)
                monitor.register_callback(slot, event, None)
                monitor.free_tool_id(slot)
            if sampler is not None and sampler_stop is not None:
                alive_before = sampler.is_alive()
                sampler_stop.set()
                sampler.join(timeout=3)
                note('independent-sampler-cleanup', before=alive_before, after=sampler.is_alive())
            if child is not None:
                before = child.poll()
                for stream in (child.stdin, child.stdout):
                    if stream is not None:
                        stream.close()
                try:
                    status = child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
                    status = child.wait(timeout=3)
                note('independent-child-cleanup', before=before, after=status)


def run_multi(source, case, root):
    source = Path(source).resolve()
    root = Path(root).resolve()
    root.mkdir(mode=0o700)
    evidence = root / 'evidence'
    evidence.mkdir(mode=0o700)
    coord = root / 'coord'
    coord.mkdir(mode=0o700)
    binary = root / 'tool'
    binary.write_bytes(b'synthetic-tool')
    processes = {}
    startup = case in ('launch-observer-error', 'launch-log-error', 'launch-popen-and-log-error',
                       'launch-register-error', 'launch-register-and-log-error')
    launch_trace = dict(faults=[], direct_rescues=0, primary_identity=False, secondary_close_identity=False)
    launched_processes = []
    saved_fd = None
    observer_fault = OSError(errno.EMFILE, 'fixture observer')
    popen_fault = PermissionError(errno.EACCES, 'fixture spawn')
    log_fault = OSError(errno.EIO, 'fixture close')
    register_fault = OSError(errno.ENOSPC, 'fixture registration')
    original_open = Path.open

    def open_log(path, *args, **kwargs):
        nonlocal saved_fd
        stream = original_open(path, *args, **kwargs)
        if not startup or path.name != 'cycle0-A.log' or args != ('wb',):
            return stream
        saved_fd = stream.fileno()
        class Log:
            def close(self):
                stream.close()
                if case in ('launch-log-error', 'launch-popen-and-log-error', 'launch-register-and-log-error'):
                    launch_trace['faults'].append('log')
                    raise log_fault
        return Log()
    server = None
    child_pid = 900001
    child_start = 222
    child_state = 'S'
    staging = root / '.yt-dlp-aria2.synthetic'
    staging.mkdir(mode=0o700)
    (staging / 'input.download').write_bytes(b'synthetic')
    orig_read_text = Path.read_text
    orig_iterdir = Path.iterdir
    orig_readlink = os.readlink
    orig_write_text = Path.write_text


    def row(pid, state='S', start=111):
        return dict(parent=800000, group=pid, session=pid, state=state, start=start)


    def state(live=None, leaks=None):
        return dict(monotonic_ns=100, live=live or {}, zombies=[], url_in_argv=leaks or [])


    class Server:
        def __init__(self, address, handler):
            nonlocal server
            self.server_port = 19001
            values = dict(zip(handler.do_GET.__code__.co_freevars,
                              (cell.cell_contents for cell in handler.do_GET.__closure__)))
            self.values = values
            server = self
        def serve_forever(self):
            raise AssertionError('Synthetic server must not execute')
        def shutdown(self):
            if case == 'url-and-systemexit-cleanup':
                raise SystemExit(0)
            if case in ('cleanup-error', 'initial-and-cleanup'):
                raise OSError(errno.EIO, 'synthetic cleanup error')
        def server_close(self):
            pass


    class Thread:
        def __init__(self, *args, **kwargs):
            pass
        def start(self):
            pass


    class Event:
        def __init__(self):
            self.open = False
        def is_set(self):
            return self.open
        def set(self):
            self.open = True
            for process in list(processes.values()):
                if server.values['gates'].get(process.label) is self:
                    process.release()
        def wait(self, timeout=None):
            return self.open


    class Process:
        def __init__(self, args, *, env, **kwargs):
            self.label = env['FIXTURE_LABEL']
            if case == 'launch-popen-and-log-error':
                launch_trace['faults'].append('popen')
                raise popen_fault
            self.pid = 810000 + len(processes)
            self.env = env
            self.returncode = None
            self.seed = json.loads(Path(env['FIXTURE_SEED']).read_text())
            self.output = Path(env['FIXTURE_OUTPUT'])
            self.final = self.output / (self.seed['title'] + ' [' + self.seed['id'] + '].mkv')
            self.cancel_pending = False
            processes[self.label] = self
            server.values['active'].add(self.label)
            if self.label in ('conflict-other-url', 'conflict-other-profile', 'truncated-other') or self.label.startswith('old-before-new-'):
                self.returncode = 75
            if self.label == 'stopping-contender':
                Path(env['FIXTURE_PLAN_GATE'] + '.ready').write_text('synthetic ready')
                self.returncode = 75
            if self.label == 'cycle2-A':
                (self.output / (self.label + '.part')).write_bytes(b'resume witness')
            info = self.output.stat()
            bucket = coord / ('resources-' + hashlib.sha256(str((info.st_dev, info.st_ino)).encode()).hexdigest())
            bucket.mkdir(exist_ok=True)
            (bucket / 'synthetic.resume.json').write_text('{"active": false}')
            if startup:
                launched_processes.append(self)
        def poll(self):
            return self.returncode
        def release(self):
            if startup:
                # Opening a transfer gate is independent of stopping this owned actor.
                return
            if self.returncode is not None:
                return
            if self.env.get('FIXTURE_SLOW_REMUX'):
                Path(self.env['FIXTURE_SLOW_REMUX']).write_text('900002')
                return
            self.final.write_bytes(server.values['media'][self.label].read_bytes())
            self.returncode = 0
            server.values['active'].discard(self.label)
        def send_signal(self, number):
            if number != signal.SIGTERM:
                raise ValueError('The terminal witness models only SIGTERM here')
            if startup:
                assert self.returncode is None
                launch_trace['direct_rescues'] += 1
            if self.label == 'stopping-owner' and child_state == 'T':
                self.cancel_pending = True
                return
            self.returncode = 143
            server.values['active'].discard(self.label)
        def wait(self, timeout=None):
            if self.returncode is None:
                raise AssertionError('Synthetic parent did not stop')
            return self.returncode


    class Observer:
        def __init__(self, token):
            if case == 'launch-observer-error':
                launch_trace['faults'].append('observer')
                raise observer_fault
            self.token = token
            self.process = None
            self.known = {}
            self.external = set()
            self.error = None
            self.leaks = set()
            self.finished_samples = 0
        def child(self, process):
            if (self.process is not None or processes.get(process.label) is not process or
                    process.env['YTDLP_QUALIFICATION_TOKEN'] != self.token):
                raise AssertionError('Wrong fixture child')
            if case in ('launch-register-error', 'launch-register-and-log-error'):
                launch_trace['faults'].append('register')
                self.error = register_fault
                raise register_fault
            self.process = process
            self.known = {process.pid: 111}
        def close(self):
            pass
        def sample(self):
            if self.error is register_fault:
                raise register_fault
            p = self.process
            # Normal scenario state is deterministic; no OS process is represented.
            if p.returncode is None:
                if p.label == 'stopping-owner':
                    return state({str(child_pid): row(child_pid, child_state, child_start)})
                return state({str(p.pid): row(p.pid)})
            self.finished_samples += 1
            final = self.finished_samples >= 2
            selected = p.label == 'cycle0-A'
            if selected and not final and case == 'previous-url':
                return state(leaks=[[p.pid, 111]])
            if selected and not final and case == 'previous-incomplete':
                return {'live': {}, 'url_in_argv': []}
            if selected and final:
                if case in ('final-live', 'identity-mismatch', 'final-live-write'):
                    return state({str(p.pid): row(p.pid)})
                if case in ('final-url', 'url-and-systemexit-cleanup'):
                    return state(leaks=[[p.pid, 111]])
                if case == 'systemexit-observation':
                    raise SystemExit(0)
                if case in ('eacces', 'eio'):
                    raise OSError(errno.EACCES if case == 'eacces' else errno.EIO,
                                  'synthetic observation error')
                if case == 'missing':
                    return None
                if case == 'empty':
                    return {}
            return state()


    def read_text(path, *args, **kwargs):
        if str(path).startswith('/proc/'):
            if str(path) == '/proc/900002/comm':
                return 'ffmpeg\n'
            if str(path) == '/proc/900001/comm':
                return 'aria2c\n'
            raise AssertionError('Unexpected procfs access in inert model')
        return orig_read_text(path, *args, **kwargs)


    def write_text(path, *args, **kwargs):
        if case == 'final-live-write' and path.name == 'cycle0-A.final-before-rescue.json':
            raise OSError(errno.EIO, 'synthetic terminal evidence failure')
        return orig_write_text(path, *args, **kwargs)


    def iterdir(path):
        if str(path).startswith('/proc/'):
            if str(path) == '/proc/900001/fd':
                return iter([Path('/proc/900001/fd/9')])
            raise AssertionError('Unexpected procfs inventory in inert model')
        return orig_iterdir(path)


    def readlink(path, *args, **kwargs):
        if str(path) == '/proc/900001/fd/9':
            return str(staging / 'input.download')
        if str(path).startswith('/proc/'):
            raise AssertionError('Unexpected procfs link access')
        return orig_readlink(path, *args, **kwargs)


    def snapshot():
        rows = {child_pid: row(child_pid, child_state, child_start)}
        for process in processes.values():
            rows[process.pid] = row(process.pid, start=112 if case == 'identity-mismatch' else 111)
        return rows


    handles = {}

    def pidfd_open(pid):
        if pid != child_pid and pid not in {p.pid for p in processes.values()}:
            raise AssertionError('Foreign synthetic pidfd target')
        fd = os.open('/dev/null', os.O_RDONLY)
        handles[fd] = pid
        return fd

    def pidfd_signal(fd, number):
        nonlocal child_state
        pid = handles[fd]
        if number == signal.SIGKILL:
            if pid not in {p.pid for p in processes.values()}:
                raise AssertionError('Foreign synthetic rescue target')
            with (root / 'rescue-record.jsonl').open('a') as stream:
                stream.write(json.dumps({'pid': pid, 'signal': number}) + '\n')
            return
        if pid != child_pid:
            raise AssertionError('Unexpected synthetic transfer target')
        if number == signal.SIGSTOP:
            child_state = 'T'
        elif number == signal.SIGCONT:
            child_state = 'S'
            process = processes['stopping-owner']
            if process.cancel_pending:
                process.returncode = 143
                (staging / 'input.download').unlink()
                staging.rmdir()
        else:
            raise AssertionError('Unexpected synthetic pidfd signal')


    def kill(pid, number):
        raise AssertionError('Numeric signaling is forbidden in the synthetic fixture')


    def flock(fd, operation):
        if 'new-before-old' in processes and processes['new-before-old'].poll() is None:
            raise BlockingIOError(errno.EWOULDBLOCK, 'synthetic lock busy')


    def check_output(args, **kwargs):
        if args == ['rpm', '--eval', '%{_arch}']:
            return 'x86_64\n'
        if args[0] == 'stat':
            return 'syntheticfs\n'
        if args[-1] == '--version':
            return '2026.6.9\n' if 'deno' not in str(args[0]) else 'deno 2.0.0\n'
        if args[-1] == 'coordination-roots':
            return str(coord) + '\n'
        if args[0] == 'ffmpeg' and '-i' in args:
            return Path(args[args.index('-i') + 1]).read_bytes()
        raise AssertionError('Unexpected synthetic check_output')


    def run(args, **kwargs):
        if args[0] != 'ffmpeg':
            raise AssertionError('Unexpected synthetic subprocess.run')
        # One complete, distinctive RGB24 frame per modelled source.
        color = hashlib.sha256(args[args.index('-i') + 1].encode()).digest()[:3]
        Path(args[-1]).write_bytes(color * (160 * 90))
        return SimpleNamespace(returncode=0)


    def trace(frame, event, arg):
        if event == 'call' and frame.f_code.co_filename == str(source) and frame.f_code.co_name == 'main':
            # Dependency injection only: the main body, assertions, finally and
            # actual __main__ entry point all execute without control-flow edits.
            values = frame.f_globals
            values['fixture_roots'] = lambda: (root, evidence)
            values['wait_until'] = lambda predicate, message, timeout=20: values['require'](predicate(), message)
            values['observer_module'].Observer = Observer
            if startup:
                record = values['qualification_failure']
                def observed_failure(failures, phase, label=None, error=None):
                    if phase == 'scenario':
                        primary = {'launch-observer-error': observer_fault, 'launch-log-error': log_fault,
                                   'launch-popen-and-log-error': popen_fault, 'launch-register-error': register_fault,
                                   'launch-register-and-log-error': register_fault}[case]
                        launch_trace['primary_identity'] = error is primary
                        launch_trace['secondary_close_identity'] = error.__cause__ is log_fault
                    return record(failures, phase, label, error)
                values['qualification_failure'] = observed_failure
            values['observer_module'].current_process = lambda pid: snapshot().get(pid)
            if case in ('initial-error', 'initial-and-cleanup'):
                values['record_fixture_environment'] = lambda *args: (_ for _ in ()).throw(OSError(errno.EIO, 'synthetic initial'))
            if case == 'export-error':
                original_export = values['preserve_fixture_evidence']
                def failing_export(*args):
                    original_export(*args)
                    raise OSError(errno.EIO, 'synthetic export')
                values['preserve_fixture_evidence'] = failing_export
            sys.settrace(None)
            return None
        return trace


    def returned(frame, event, value):
        if event == 'return' and frame.f_code.co_name == 'main' and frame.f_code.co_filename == str(source):
            outcome = {'returned': value}
            if startup:
                launch_trace['started'] = len(launched_processes)
                launch_trace['active'] = sum(p.returncode is None for p in launched_processes)
                closed = saved_fd is None
                if saved_fd is not None:
                    try:
                        os.fstat(saved_fd)
                    except OSError as error:
                        closed = error.errno == errno.EBADF
                launch_trace['log_fd_released'] = closed
                outcome['launch_observations'] = launch_trace
            (root / 'main-return.json').write_text(json.dumps(outcome))

    # The isolated shfmt verifier runs with a numeric UID that may have no
    # passwd entry. Keep Path.home() inside this private fixture in every job.
    fixture_env = {'HOME': str(root), 'YTDLP_REAL_BINARY': str(binary), 'YTDLP_QUALIFY_ZENITY_EVENTS': '0'}
    # All substituted identities/events are inert data. Any unexpected process I/O
    # raises, rather than falling through to the host.
    with mock.patch.object(sys, 'argv', [str(source)]), \
         mock.patch.dict(os.environ, fixture_env), \
         mock.patch('http.server.ThreadingHTTPServer', Server), \
         mock.patch('threading.Thread', Thread), mock.patch('threading.Event', Event), \
         mock.patch('subprocess.Popen', Process), mock.patch('subprocess.run', run), \
         mock.patch('subprocess.check_output', check_output), \
         mock.patch('shutil.which', lambda name: str(binary) if name != 'deno' else str(root / 'deno')), \
         mock.patch.object(Path, 'open', open_log), \
         mock.patch.object(Path, 'read_text', read_text), mock.patch.object(Path, 'write_text', write_text), \
         mock.patch.object(Path, 'iterdir', iterdir), \
         mock.patch('os.readlink', readlink), mock.patch('fcntl.flock', flock), \
         mock.patch('os.kill', kill), mock.patch('os.pidfd_open', pidfd_open), \
         mock.patch('signal.pidfd_send_signal', pidfd_signal):
        (root / 'deno').write_bytes(b'synthetic deno')
        os.environ.pop('YTDLP_LEGACY_ENGINE', None)
        caller_trace = sys.gettrace()
        caller_profile = sys.getprofile()
        try:
            sys.settrace(trace)
            sys.setprofile(returned)
            runpy.run_path(str(source), run_name='__main__')
        finally:
            sys.setprofile(caller_profile)
            sys.settrace(caller_trace)
