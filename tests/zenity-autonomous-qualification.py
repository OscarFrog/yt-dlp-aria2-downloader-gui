# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui tests/zenity-autonomous-qualification.py.

Qualify real Zenity outcomes with isolated synthetic media, observed window
events and process identities; reject missing evidence before any fixture rescue.
"""

import argparse
from contextlib import ExitStack, contextmanager
import ctypes
import errno
import fcntl
from functools import partial
import hashlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time

PROJECT = Path(__file__).resolve().parent.parent
FIXTURE_FRAME_WIDTH, FIXTURE_FRAME_HEIGHT = 160, 90
ORDINARY = ('success', 'error', 'cancel-transfer', 'cancel-ffmpeg',
            'signal-entry', 'signal-progress', 'new-download', 'open-folder')
SCENARIOS = ORDINARY + ('cancel-success-race',)
MATRIX = tuple((name, name) for name in ORDINARY) + tuple(
    ('cancel-success-race', f'cancel-success-race-{index:02}') for index in range(10))
DIAGNOSTICS = None
ADMISSION_INTERRUPTS = None
FIRST_QUALIFICATION_SIGNAL = None
ADMISSION_PHASE = None
ADMISSION_OPERATION = None
ADMISSION_EVENTS = {}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, PROJECT / 'tests' / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AdmissionInterrupts:
    def __init__(self):
        self.first: BaseException | None = None
        self.active_error: BaseException | None = None
        self.deferring = True


def admission_operation_failed(error, *, at_operation=False):
    if ADMISSION_PHASE is None or getattr(error, '_qualification_interrupt', False):
        return
    fault = {'phase': ADMISSION_PHASE, 'category': 'other'}
    if isinstance(error, OSError):
        fault['category'] = 'OSError'
        if type(error.errno) is int and 0 < error.errno < 4096:
            fault['errno'] = error.errno
    elif isinstance(error, ValueError):
        fault['category'] = 'ValueError'
    ADMISSION_EVENTS.setdefault('operation', (fault, at_operation, ADMISSION_OPERATION))


@contextmanager
def admission_operation():
    """Identify a single syscall while Python may be delivering its result or exception."""
    global ADMISSION_OPERATION
    previous = ADMISSION_OPERATION
    ADMISSION_OPERATION = object()
    try:
        yield
    except OSError as error:
        admission_operation_failed(error, at_operation=True)
        raise
    finally:
        ADMISSION_OPERATION = previous


@contextmanager
def admission_phase(phase):
    """Scope an admission observation without deferring signals during blocking work."""
    global ADMISSION_PHASE
    previous = ADMISSION_PHASE
    ADMISSION_PHASE = phase
    try:
        yield
    except BaseException as error:
        # A first exception seen only at this outer boundary has no precise relative timing.
        admission_operation_failed(error)
        raise
    finally:
        ADMISSION_PHASE = previous


def admission_summary(summary):
    """Expose at most two controlled first observations and their established order."""
    events = ADMISSION_EVENTS.copy()
    signal_entry = events.get('signal')
    stop = signal_entry[0] if signal_entry else None
    entry = events.get('operation')
    if not entry and (not stop or stop['phase'] == 'unknown'):
        return summary
    observation = {'first_signal': stop, 'first_operation_failure': entry[0] if entry else None,
                   'observed_order': None}
    if signal_entry and entry:
        signal_first = next(iter(events)) == 'signal'
        same_unfinished_call = signal_first and signal_entry[2] is not None and signal_entry[2] is entry[2]
        if entry[1] and signal_entry[1] and signal_entry[0]['phase'] != 'unknown' and not same_unfinished_call:
            observation['observed_order'] = 'signal-first' if signal_first else 'operation-first'
        else:
            observation['observed_order'] = 'unknown'
    return dict(summary, admission_observation=observation)


def qualification_interrupt(number, _frame):
    global FIRST_QUALIFICATION_SIGNAL
    # The first stop request ends this invocation, including exception delivery to its caller.
    if FIRST_QUALIFICATION_SIGNAL is None:
        FIRST_QUALIFICATION_SIGNAL = number
        if number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            stop = {'number': int(number), 'phase': ADMISSION_PHASE or 'unknown'}
            # An exception may already be unwinding inside the operation, before its caller can observe it.
            known_boundary = 'operation' in ADMISSION_EVENTS or sys.exception() is None
            ADMISSION_EVENTS.setdefault('signal', (stop, known_boundary, ADMISSION_OPERATION))
    message = f'Qualification interrupted by signal {number}'
    error = InterruptedError(f'Qualification interrupted by signal {FIRST_QUALIFICATION_SIGNAL}')
    setattr(error, '_qualification_interrupt', True)
    if number != FIRST_QUALIFICATION_SIGNAL:
        error.add_note(message)
    state = ADMISSION_INTERRUPTS
    if state is None:
        first = sys.exception()
        if first is not None and getattr(first, '_admission_failure', False):
            first.add_note(message)
            return
        raise error
    if state.first is None:
        state.first = error
        state.active_error = sys.exception()
    if not state.deferring:
        raise state.first

@contextmanager
def admission_update():
    """Defer campaign signals only through a bounded ownership transition."""
    global ADMISSION_INTERRUPTS
    if ADMISSION_INTERRUPTS is not None:
        yield
        return
    state = AdmissionInterrupts()
    ADMISSION_INTERRUPTS = state
    try:
        try:
            yield
        except BaseException as first:
            if state.first is not None and state.first is not first:
                first.add_note(str(state.first))
            state.first = first
        # A signal received during delivery must select the already committed outcome.
        state.deferring = False
        if state.first is not None:
            setattr(state.first, '_admission_failure', True)
            raise state.first
    finally:
        ADMISSION_INTERRUPTS = None


@admission_phase('release')
def close_admissions(received, selected=None):
    """Retire Linux FDs once, retaining the first close failure and releasing the rest."""
    first = None
    with admission_update():
        closing = tuple(reversed(received)) if selected is None else (selected,)
        for fd in closing:
            received.remove(fd)
            try:
                with admission_operation():
                    os.close(fd)
            except OSError as error:
                if first is None:
                    first = error
                else:
                    first.add_note(f'Another admission close failed (errno {error.errno}).')
        if first is not None:
            raise first


@contextmanager
def trial_admission(received, stream):
    """Consume one admission while the campaign owns the unused descriptors."""
    with gui_start_scope('native admission') as resources:
        resources.callback(close_admissions, received, stream.fileno())
        yield resources.enter_context(stream)


@admission_phase('acquisition')
def trial_admissions(labels, resources, *, channels=None):
    """Receive one admission per leaf and, on request, its private sampler socket."""
    # Other same-UID processes must not reopen the unused capabilities via procfs.
    require(ctypes.CDLL(None).prctl(4, 0, 0, 0, 0) == 0, 'Cannot protect admission descriptors')
    fds = []
    # The cleanup sees the whole packet even if signal delivery interrupts validation.
    resources.callback(lambda: close_admissions(fds))
    incoming = None
    try:
        with admission_update():
            incoming = socket.socket(fileno=0)
        # Keep the potentially indefinite wait interruptible; the actual transfer must not block.
        select.select([incoming], [], [])
        with admission_update(), gui_start_scope('admission socket mode') as restore:
            restore.callback(os.set_blocking, 0, os.get_blocking(0))
            os.set_blocking(0, False)
            with admission_operation():
                count = len(labels) * (2 if channels is not None else 1)
                data, fds, flags, _ = socket.recv_fds(incoming, 1024, count)
    finally:
        if incoming is not None:
            incoming.detach()
    handles = [resources.enter_context(os.fdopen(fd, 'wb', buffering=0, closefd=False)) for fd in fds]
    with open(os.devnull, 'rb') as empty:
        os.dup2(empty.fileno(), 0)
    prefix = b'S1 ' if channels is not None else b''
    require(not flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) and
            data == prefix + ' '.join(labels).encode('ascii') and len(fds) == count,
            'Incomplete native cgroup admissions')
    admissions = {}
    identities = set()
    for label, stream in zip(labels, handles[:len(labels)], strict=True):
        fd = stream.fileno()
        os.set_inheritable(fd, False)
        expected = (Path('/qualification/trials') / label / 'members').stat()
        require(fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_WRONLY and
                os.path.samestat(os.fstat(fd), expected), 'Wrong native cgroup admission')
        identities.add((expected.st_dev, expected.st_ino))
        admissions[label] = trial_admission(fds, stream)
    require(len(identities) == len(labels), 'Reused native cgroup admission')
    if channels is not None:
        for label, stream in zip(labels, handles[len(labels):], strict=True):
            fd = stream.fileno()
            os.set_inheritable(fd, False)
            info = os.fstat(fd)
            require(stat.S_ISSOCK(info.st_mode) and (info.st_dev, info.st_ino) not in identities,
                    'Invalid or reused sampling channel')
            identities.add((info.st_dev, info.st_ino))
            with socket.socket(fileno=os.dup(fd)) as peer:
                require(peer.family == socket.AF_UNIX and peer.type == socket.SOCK_SEQPACKET
                        and not peer.getpeername() and not peer.getsockname(), 'Invalid sampling socket')
            channels[label] = trial_admission(fds, stream)
    return admissions


@contextmanager
def gui_start_scope(phase):
    with ExitStack() as resources:
        try:
            yield resources
        except BaseException as first:
            try:
                resources.close()
            except OSError as secondary:
                first.add_note(f'GUI {phase} close also failed (errno {secondary.errno}).')
            raise


def launch_gui(env, log, admission):
    reader, writer = os.pipe()
    process = None
    try:
        with gui_start_scope('admission read') as reading:
            reading.callback(os.close, reader)
            with gui_start_scope('admission write') as writing:
                writing.callback(os.close, writer)
                command = ['bash', '-c',
                           'ready=$1; member=$2; shift 2; printf 0 >&"$member" || exit 125; '
                           'exec {member}>&-; printf R >&"$ready" || exit 125; exec {ready}>&-; exec "$@"',
                           'qualification', str(writer), str(admission.fileno()),
                           'bash', str(PROJECT / 'src/download-video-gui.sh')]
                process = subprocess.Popen(command, pass_fds=(writer, admission.fileno()),
                                           env=env, stdout=log, stderr=subprocess.STDOUT)
            require(select.select([reader], [], [], 5)[0] and os.read(reader, 1) == b'R',
                    'GUI did not acknowledge cgroup admission')
    except BaseException as first:
        if process is not None:
            kill_error = None
            try:
                process.kill()
            except OSError as error:
                kill_error = error
            try:
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired) as secondary:
                if kill_error is None:
                    raise first from secondary
                first.add_note('GUI admission child wait also failed.')
            if kill_error is not None:
                raise first from kill_error
        raise
    return process


def kill_and_wait_child(process, timeout):
    """Wait for the owned direct child even if the rescue signal is refused."""
    try:
        process.kill()
    except BaseException as first:
        try:
            process.wait(timeout=timeout)
        except BaseException as secondary:
            raise first from secondary
        raise
    process.wait(timeout=timeout)


def application_leaf_populated(label):
    path = Path('/qualification/trials') / label / 'events'
    events = dict(line.split() for line in path.read_text().splitlines())
    require(events.get('populated') in ('0', '1'), 'Invalid application cgroup event')
    return events['populated'] == '1'


def validate_progress_cancel(row, mapped, *, observed_through_ns):
    # X11 records the intended target before sending the key pair. The real
    # Zenity child's subsequent response completes the evidence for the action.
    title = f"qualification:{row['label']}:progress"
    actions = [event for event in row['events'] if event.get('action') == 'cancel']
    windows = [event for event in mapped if event.get('dialog') == 'progress' and event.get('title') == title]
    responses = [event for event in row['events'] if event.get('event') == 'dialog-result' and
                 event.get('dialog') == 'progress' and event.get('title') == title]
    reason = 'Cancel action and response do not match the mapped progress window'
    require(len(actions) == len(windows) == len(responses) == 1, reason)
    action, window, response = actions[0], windows[0], responses[0]
    require(action.get('event') == 'input-action' and action.get('real_window') is True and
            action.get('title') == title and
            window.get('real_window') is True and type(window.get('window')) is int and window['window'] > 0 and
            type(action.get('window')) is int and action['window'] == window['window'] and
            type(response.get('status')) is int and response['status'] == 1 and
            all(type(value) is int and value > 0 for value in (window.get('monotonic_ns'), row['closure_ns'],
                action.get('monotonic_ns'), response.get('monotonic_ns'), observed_through_ns)) and
            window['monotonic_ns'] <= row['closure_ns'] <= action['monotonic_ns'] <=
            response['monotonic_ns'] <= observed_through_ns, reason)
    return action['monotonic_ns']


def validate_scenario(row):
    """Check only explicit observations; absent data never means quiescence."""
    required = {'scenario', 'label', 'status', 'events', 'output_present', 'output_verified',
                'observer_error', 'final_live', 'final_windows', 'url_in_argv', 'stage',
                'closure_ns', 'exit_ns', 'diagnostics_clean', 'state_clean',
                'result_discovered', 'result_published', 'partial_retained'}
    require(isinstance(row, dict) and required <= row.keys(), 'Incomplete scenario evidence')
    require(row.get('process_scope') == 'native-application-cgroup'
            and row.get('terminal_populated') is False, 'Missing empty native application scope')
    scenario, events = row['scenario'], row['events']
    require(scenario in SCENARIOS, 'Unknown scenario')
    require(isinstance(row['label'], str) and bool(row['label']), 'Missing scenario label')
    require(type(row['status']) is int, 'Missing collected GUI status')
    require(isinstance(events, list) and bool(events), 'Missing dialog evidence')
    for key in ('output_present', 'output_verified', 'observer_error',
                'result_discovered', 'result_published', 'partial_retained'):
        require(type(row[key]) is bool, 'Invalid boolean evidence')
    require(row['partial_retained'] == (row['output_present'] and not row['result_published']),
            'Unconfirmed retained media evidence is contradictory')
    require(scenario == 'signal-entry' or row['result_discovered'], 'GUI result-file boundary was not observed')
    require(not row['observer_error'], 'Process observation failed')
    require(row['diagnostics_clean'] is True and row['state_clean'] is True,
            'Potential URL exposure in GUI diagnostics or retained state')
    require(isinstance(row['final_live'], dict) and not row['final_live'], 'Live process residue')
    require(isinstance(row['final_windows'], list) and not row['final_windows'], 'Mapped window residue')
    require(isinstance(row['url_in_argv'], list) and not row['url_in_argv'], 'URL argument exposure')
    require(isinstance(row['stage'], dict), 'Missing stage witness')
    for key in ('transfer_active', 'ffmpeg_active'):
        require(type(row['stage'].get(key)) is bool, 'Missing stage witness')
    require(type(row['exit_ns']) is int and row['exit_ns'] > 0, 'Missing terminal timestamp')
    if row['closure_ns'] is not None:
        require(type(row['closure_ns']) is int and
                0 < row['closure_ns'] <= row['exit_ns'] <= row['closure_ns'] + 10_000_000_000,
                'Semantic shutdown exceeded ten seconds')
    if scenario.startswith(('cancel-', 'signal-')):
        require(row['closure_ns'] is not None, 'Missing closure timestamp')
    for event in events:
        require(isinstance(event, dict) and type(event.get('monotonic_ns')) is int and
                event['monotonic_ns'] > 0, 'Invalid event identity')
        require(event.get('event') != 'adapter-failed-before-rescue', 'Event adapter failed')
    mapped = [event for event in events if event.get('event') == 'window-mapped']
    for event in events:
        if event.get('event') in ('window-mapped', 'folder-mapped', 'progress-rendered'):
            require(event.get('real_window') is True and type(event.get('window')) is int and
                    event['window'] > 0, 'Missing real window identity')
            require(isinstance(event.get('screenshot'), str) and
                    re.fullmatch(r'window-[0-9]+-[0-9]+[.]ppm', event['screenshot']) and
                    isinstance(event.get('screenshot_sha256'), str) and
                    re.fullmatch(r'[0-9a-f]{64}', event['screenshot_sha256']), 'Missing captured window pixels')
            require(all(type(event.get(key)) is int and 1 <= event[key] <= 4096
                        for key in ('width', 'height')), 'Invalid captured window geometry')
    success = [event for event in mapped if event.get('classification') == 'success']
    errors = [event for event in mapped if event.get('classification') == 'error']
    progress = [event for event in events if event.get('event') == 'progress-value']
    values = [event.get('value') for event in progress]
    require(all(type(value) is int and 0 <= value <= 100 for value in values), 'Invalid progress value')
    require(values == sorted(values), 'Displayed progress moved backwards')
    if scenario != 'signal-entry':
        require(any(event.get('dialog') == 'progress' for event in mapped), 'No real progress window')
        require(bool(values), 'No observed progress protocol')
    if row['status'] == 0 and scenario != 'signal-entry':
        require(row['result_published'] and row['output_present'] and row['output_verified'],
                'Success without the published GUI result and verified media')
        require(bool(success) and not errors, 'Success lacks an unambiguous real completion dialog')
        require(all(event.get('displayed_path_exact') is True and
                    isinstance(event.get('displayed_path_sha256'), str) and
                    re.fullmatch(r'[0-9a-f]{64}', event['displayed_path_sha256'])
                    for event in success), 'Success displayed an unbound media path')
    else:
        require(not row['result_published'], 'Failure contradicts the published GUI result')
        require(not row['output_verified'] or row['output_present'], 'Verified media has no path')
        require(not success, 'False success dialog')
    if scenario in ('success', 'new-download', 'open-folder'):
        require(row['status'] == 0, 'Successful scenario failed')
    elif scenario == 'error':
        # The direct aria2 transport preserves its resource-not-found status;
        # this controlled HTTP 404 must not pass as another preflight failure.
        require(row['status'] == 3 and bool(errors), 'Error scenario did not report the expected media failure')
        require(not row['output_present'], 'Controlled HTTP failure unexpectedly produced media')
        require(any(event.get('event') == 'http-error-response' and event.get('status') == 404 and
                    event['monotonic_ns'] < errors[0]['monotonic_ns'] for event in events),
                'Error scenario never reached its controlled HTTP failure')
    elif scenario.startswith('signal-'):
        require(row['status'] == 143 and not errors, 'Signal produced a false result')
        kind = 'entry' if scenario == 'signal-entry' else 'progress'
        if scenario == 'signal-entry':
            require(not row['output_present'] and not row['result_discovered'],
                    'Initial-entry signal unexpectedly launched media work')
        require(any(event.get('dialog') == kind and event['monotonic_ns'] < row['closure_ns']
                    for event in mapped), 'Signal window was not mapped before closure')
        if scenario == 'signal-progress':
            require(row['stage']['transfer_active'] and len(set(values)) >= 2,
                    'Signal preceded observable transfer progress')
            require(any(event.get('event') == 'progress-rendered' and
                        5 <= event.get('value', 0) < 99 and event['monotonic_ns'] < row['closure_ns']
                        for event in events), 'Signal preceded visibly rendered transfer progress')
    elif scenario in ('cancel-transfer', 'cancel-ffmpeg'):
        require(row['status'] == 130 and not errors, 'Cancellation produced a false result')
        stage = 'transfer_active' if scenario == 'cancel-transfer' else 'ffmpeg_active'
        require(row['stage'][stage], 'Cancellation missed its active stage')
        if scenario == 'cancel-transfer':
            require(any(event.get('event') == 'progress-rendered' and
                        5 <= event.get('value', 0) < 99 and event['monotonic_ns'] < row['closure_ns']
                        for event in events), 'Cancellation preceded visibly rendered transfer progress')
        validate_progress_cancel(row, mapped, observed_through_ns=row['exit_ns'])
    elif scenario == 'cancel-success-race':
        attempts = [event for event in events if event.get('event') == 'race-attempt']
        require(len(attempts) == 1 and type(attempts[0].get('mapped')) is bool and
                type(attempts[0].get('action_after_complete')) is bool, 'Missing completion race attempt')
        attempt = attempts[0]
        side = row.get('race_side')
        require(side in ('before-publication', 'after-publication'), 'Missing publication race side')
        threshold = 97 if side == 'before-publication' else 100
        require(any(event['value'] >= threshold and event['monotonic_ns'] <= attempt['monotonic_ns']
                    for event in progress), 'Race attempt was not near completion')
        require(row['status'] in (0, 130) and not errors, 'Completion race produced a false failure')
        require(attempt['mapped'] and not attempt['action_after_complete'], 'Race skipped a real action')
        if side == 'before-publication':
            require(row['status'] == 130 and attempt.get('result_published') is False and
                    attempt.get('ffmpeg_active') is True, 'Race missed active remux before publication')
        else:
            require(row['status'] == 0 and attempt.get('final_present') is True and
                    attempt.get('result_published') is True and attempt.get('final_verified') is True,
                    'Published completion was misclassified')
        require(validate_progress_cancel(row, mapped, observed_through_ns=row['exit_ns']) >= attempt['monotonic_ns'],
                'Race never attempted a real Cancel action')
    if scenario not in ('new-download', 'open-folder'):
        return
    question_title = f"qualification:{row['label']}:question"
    selected = [event for event in events if event.get('event') == 'dialog-result' and
                event.get('selected_action') == scenario]
    require(len(selected) == 1 and
            all(event.get('dialog') == 'question' and event.get('title') == question_title
                for event in (success[0], selected[0])),
            'The completion choice does not match the attributed question')
    if scenario == 'new-download':
        entry_title = f"qualification:{row['label']}:entry"
        entries = [event for event in mapped if event.get('dialog') == 'entry']
        require(type(selected[0].get('status')) is int and selected[0]['status'] in (0, 1) and
                len(entries) == 1 and entries[0].get('title') == entry_title and
                success[0]['monotonic_ns'] < selected[0]['monotonic_ns'] < entries[0]['monotonic_ns'],
                'New download did not causally open a fresh real entry')
        require(any(event.get('event') == 'dialog-result' and event.get('dialog') == 'entry' and
                    event.get('title') == entry_title and type(event.get('status')) is int and
                    event['status'] == 1 and event['monotonic_ns'] > entries[0]['monotonic_ns']
                    for event in events), 'Second entry did not cancel cleanly')
    else:
        folders = [event for event in events if event.get('event') == 'folder-mapped']
        closed = [event for event in events if event.get('event') == 'folder-closed']
        exited = [event for event in events if event.get('event') == 'folder-gui-exited']
        require(len(folders) == 1 and folders[0].get('destination_exact') is True and
                folders[0].get('real_window') is True and folders[0].get('location_property_exact') is True,
                'Selected destination was not visibly opened')
        require(type(selected[0].get('status')) is int and selected[0]['status'] == 0 and
                success[0]['monotonic_ns'] < selected[0]['monotonic_ns'] < folders[0]['monotonic_ns'],
                'Selected folder lacks a causal Open folder button action')
        require(len(exited) == 1 and exited[0].get('viewer_alive') is True and
                exited[0]['monotonic_ns'] >= row['exit_ns'] and
                folders[0]['monotonic_ns'] < exited[0]['monotonic_ns'],
                'Selected folder did not survive GUI exit')
        require(len(closed) == 1 and type(closed[0].get('viewer_status')) is int and
                closed[0]['viewer_status'] == 0 and closed[0]['monotonic_ns'] > exited[0]['monotonic_ns'],
                'Isolated file manager did not close after GUI exit')


def validate_evidence(evidence):
    require(isinstance(evidence, dict) and type(evidence.get('schema')) is int and evidence['schema'] == 1 and
            isinstance(evidence.get('scenarios'), list), 'Invalid qualification schema')
    rows = evidence['scenarios']
    require(len(rows) == 18, 'All eight ordinary cases and ten races are required')
    for row in rows:
        validate_scenario(row)
    require(len({row['label'] for row in rows}) == 18, 'Repeated invocation label')
    require(all(sum(row['scenario'] == name for row in rows) == 1 for name in ORDINARY) and
            sum(row['scenario'] == 'cancel-success-race' for row in rows) == 10,
            'Incomplete scenario matrix')
    require(all(sum(row.get('race_side') == side for row in rows
                    if row['scenario'] == 'cancel-success-race') == 5
                for side in ('before-publication', 'after-publication')), 'Both publication race sides need five trials')


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n')
    path.chmod(0o600)


def validate_process_observation(state):
    """Require explicit process evidence before judging or rescuing identities."""
    require(isinstance(state, dict) and type(state.get('monotonic_ns')) is int and
            state['monotonic_ns'] >= 0 and isinstance(state.get('live'), dict) and
            isinstance(state.get('zombies'), list) and isinstance(state.get('url_in_argv'), list),
            'Incomplete terminal process observation')
    for pid, identity in state['live'].items():
        require(isinstance(pid, str) and re.fullmatch(r'[1-9][0-9]*', pid) and
                isinstance(identity, dict) and type(identity.get('start')) is int and
                identity['start'] >= 0 and isinstance(identity.get('state'), str) and
                identity['state'] in ('R', 'S', 'D', 'Z', 'T', 't', 'X', 'x', 'K', 'W', 'P', 'I') and
                all(type(identity.get(key)) is int and identity[key] >= 0
                    for key in ('parent', 'group', 'session')), 'Invalid observed process identity')
    require(all(type(pid) is int and pid > 0 and str(pid) not in state['live']
                for pid in state['zombies']), 'Invalid observed quiescent identity')
    require(all(isinstance(identity, (list, tuple)) and len(identity) == 2 and
                type(identity[0]) is int and identity[0] > 0 and
                type(identity[1]) is int and identity[1] >= 0
                for identity in state['url_in_argv']), 'Invalid observed privacy identity')


def source_identity():
    inventory = subprocess.check_output([str(PROJECT / 'scripts/git-inspect.sh'), 'inventory'],
                                        cwd=PROJECT, env={'PATH': '/usr/bin:/bin'}, text=True, timeout=10)
    names = inventory.splitlines()
    require(names and len(names) == len(set(names)), 'Source inventory is empty or ambiguous')
    result = {}
    for name in names:
        path = PROJECT / name
        require(not Path(name).is_absolute() and '..' not in Path(name).parts and
                path.is_file() and not path.is_symlink(), 'Source inventory contains an unsupported path')
        result[name] = dict(sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                           mode=stat.S_IMODE(path.stat().st_mode))
    return result


def inspect_private_state(path):
    """Reject incomplete inventories instead of treating unreadable state as clean."""
    def scan(directory):
        clean = True
        with os.scandir(directory) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                require(stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode),
                        'Unexpected retained-state file type')
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                if stat.S_ISDIR(info.st_mode):
                    flags |= os.O_DIRECTORY
                child = os.open(entry.name, flags, dir_fd=directory)
                try:
                    opened = os.fstat(child)
                    require((opened.st_dev, opened.st_ino, opened.st_mode) ==
                            (info.st_dev, info.st_ino, info.st_mode), 'Retained state changed during inventory')
                    if stat.S_ISDIR(opened.st_mode):
                        clean = scan(child) and clean
                    else:
                        tail = b''
                        while True:
                            chunk = os.read(child, 65536)
                            if not chunk:
                                break
                            data = tail + chunk
                            if re.search(rb'https?://', data, re.IGNORECASE):
                                clean = False
                            tail = data[-7:]
                        after = os.fstat(child)
                        require((opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns) ==
                                (after.st_size, after.st_mtime_ns, after.st_ctime_ns),
                                'Retained state changed during privacy inspection')
                finally:
                    os.close(child)
        return clean

    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
                'Retained-state root is not private')
        return scan(directory)
    finally:
        os.close(directory)


def privacy_evidence(root, raw):
    """Never copy an uninspected raw GUI diagnostic into exported evidence."""
    payload = raw.read_bytes()
    diagnostics_clean = re.search(rb'https?://', payload, re.IGNORECASE) is None
    state_clean = inspect_private_state(root / 'state')
    if diagnostics_clean and state_clean:
        destination = root / (raw.stem + '.log')
        with destination.open('xb') as stream:
            stream.write(payload)
    # Raw data remains private while the GUI runs. Even failing diagnostic
    # bytes must not be retained as a purported qualification artifact.
    raw.unlink()
    return diagnostics_clean, state_clean


def export_evidence(root, evidence, summary):
    """Publish a passing verdict only after every selected artifact was copied."""
    provisional = dict(summary, passed=False)
    locations = (root,) if root == evidence else (root, evidence)
    try:
        for directory in locations:
            write_json(directory / 'summary.json', provisional)
        for path in sorted(root.iterdir()):
            if (path.name == 'summary.json' or path.suffix not in ('.json', '.jsonl', '.log', '.ppm')
                    or '.seed.' in path.name):
                continue
            info = path.lstat()
            require(stat.S_ISREG(info.st_mode), 'Evidence artifact is not a regular file')
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as source:
                opened = os.fstat(source.fileno())
                require((opened.st_dev, opened.st_ino) == (info.st_dev, info.st_ino),
                        'Evidence artifact changed before export')
                if path.suffix == '.log':
                    require(not re.search(rb'https?://', source.read(), re.IGNORECASE),
                            'Potential URL exposure prevents evidence export')
                    source.seek(0)
                if root != evidence:
                    target = evidence / path.name
                    with target.open('xb') as destination:
                        shutil.copyfileobj(source, destination)
                    target.chmod(0o600)
        for directory in locations:
            write_json(directory / 'summary.json', summary)
    except BaseException as error:
        failed = dict(provisional, failure=summary.get('failure') or 'Qualification evidence export failed.',
                      errors=[*summary.get('errors', []),
                              {'phase': 'Qualification evidence export failed.',
                               'category': type(error).__name__}])
        for directory in locations:
            try:
                write_json(directory / 'summary.json', failed)
            except BaseException:
                # A truncated/absent report is preferable to a stale PASS if
                # storage cannot record the failure. The caller still fails.
                try:
                    (directory / 'summary.json').unlink(missing_ok=True)
                except BaseException:
                    pass
        raise


def read_events(path, label, complete=False):
    with gui_start_scope('dialog evidence') as resources:
        try:
            stream = resources.enter_context(open(
                path, 'rb', opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)))
        except FileNotFoundError:
            if complete:
                raise
            return []
        require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), 'Dialog evidence must be a regular file')
        content = stream.read()
    # Writers commit a record with LF. A bare CR cannot hide a record in the middle.
    lines = content.split(b'\n')
    tail = lines.pop()
    require(not complete or not tail, 'Truncated final dialog evidence')
    rows = []
    for line in lines:
        row = json.loads(line)
        title_owner = re.match(r'qualification:([^:]+):', row.get('title', ''))
        if title_owner and 'label' in row:
            require(row['label'] == title_owner.group(1), 'Conflicting dialog event attribution')
        if (title_owner and title_owner.group(1) == label) or row.get('label') == label:
            rows.append(row)
    return rows


def read_engine_argv(path):
    with path.open('rb') as stream:
        raw = stream.read(8 * 1024 * 1024 + 1)
    require(len(raw) <= 8 * 1024 * 1024, 'Engine arguments exceed the native read bound')
    return raw


class ResultWitness:
    """Observe the GUI's real atomic result through its attributed engine argv.

    A native remux may retain a final-named partial. Only the separate published
    result record authenticates successful media; a pathname is not that record.
    """
    def __init__(self, expected_final, observer_module):
        self.expected_final = Path(expected_final)
        self.observer_module = observer_module
        self.parent_fd = None
        self.parent_identity = None
        self.engine_identity = None
        self.result_path = None
        self.published_ns = None
        self.record_sha256 = None

    def _stat(self, pid, stage):
        try:
            return self.observer_module.process_generation(str(pid))
        except self.observer_module.ObservationError as error:
            error.result_stat_stage = stage
            raise

    def check_held_parent(self):
        parent = self.result_path.parent
        try:
            current = parent.stat(follow_symlinks=False)
        except FileNotFoundError:
            # A directory removed by normal GUI cleanup can hold no new record.
            require(os.fstat(self.parent_fd).st_nlink == 0, 'GUI lost its named result parent')
            return
        require((current.st_dev, current.st_ino) == self.parent_identity and parent.resolve() == parent and
                current.st_uid == os.getuid() and stat.S_IMODE(current.st_mode) == 0o700, 'GUI replaced its result parent')

    def observe(self, state):
        engine = os.fsencode(PROJECT / 'src/download-video.sh')
        for pid, start, same_operand in state['result_candidates']:
            # A fresh complete argv from the bound generation names the same
            # operand. Publication still needs a validated record at our held fd.
            if same_operand and self.parent_fd is not None and self.engine_identity == (pid, start):
                self.check_held_parent()
                continue
            try:
                current = self._stat(pid, 'before-argv')
                if current != start:
                    continue
                raw = read_engine_argv(Path(f'/proc/{pid}/cmdline'))
                current = self._stat(pid, 'after-argv')
                if current != start or not raw:
                    continue
                require(raw.endswith(b'\0'), 'Truncated engine arguments')
                argv = raw[:-1].split(b'\0')
                if (len(argv) < 7 or argv[0] not in (b'bash', b'/usr/bin/bash', b'/bin/bash') or
                        argv[1:3] != [engine, b'--output-dir'] or not argv[3] or
                        argv[4:6] != [b'--machine-progress', b'--result-file']):
                    continue
                require(len(argv) >= 9 and argv[6] and argv[7] == b'--url-file' and argv[8] and
                        b'--result-file' not in argv[9:], 'Invalid observed GUI result arguments')
                candidate = Path(os.fsdecode(argv[6]))
                require(candidate.is_absolute() and candidate.name == 'result.txt' and
                        candidate.parent.resolve() == candidate.parent, 'Unsafe observed GUI result path')
                if self.result_path is not None:
                    require(candidate == self.result_path, 'GUI changed its result-file boundary')
                    self.check_held_parent()
                    self.engine_identity = (pid, start)
                    continue
                handle = os.open(candidate.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    info = os.fstat(handle)
                    require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
                            'GUI result parent is not private')
                except BaseException as first:
                    try:
                        os.close(handle)
                    except OSError as secondary:
                        raise first from secondary
                    raise
                self.parent_identity = (info.st_dev, info.st_ino)
                self.parent_fd = handle
                self.result_path = candidate
                self.engine_identity = (pid, start)
            except (FileNotFoundError, ProcessLookupError):
                # A vanished attributed engine does not manufacture a result;
                # successful scenarios still require explicit prior admission.
                continue
        return self.refresh()

    def read_record(self):
        """Inspect one record from the held private parent without committing an observation."""
        require(self.parent_fd is not None, 'Result parent was not acquired')
        try:
            handle = os.open('result.txt', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=self.parent_fd)
        except FileNotFoundError:
            return None
        try:
            info = os.fstat(handle)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and
                    stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 4096,
                    'Invalid published GUI result identity')
            payload = os.read(handle, 4097)
            require(len(payload) == info.st_size, 'Incomplete published GUI result record')
            require(payload == os.fsencode(self.expected_final) + b'\n',
                    'Published GUI result does not name the selected media')
            after = os.fstat(handle)
            require((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) ==
                    (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns),
                    'Published GUI result changed during observation')
            require(self.expected_final.is_file() and not self.expected_final.is_symlink(),
                    'Published GUI result lacks regular media')
        except BaseException as first:
            try:
                os.close(handle)
            except OSError as secondary:
                raise first from secondary
            raise
        else:
            os.close(handle)
        return hashlib.sha256(payload).hexdigest()

    def refresh(self):
        if self.parent_fd is not None:
            digest = self.read_record()
            if digest is not None and self.published_ns is None:
                self.check_held_parent()
                self.published_ns, self.record_sha256 = time.monotonic_ns(), digest
        return dict(result_discovered=self.result_path is not None,
                    result_published=self.published_ns is not None,
                    published_ns=self.published_ns, record_sha256=self.record_sha256)

    def close(self):
        if self.parent_fd is not None:
            # Linux releases the descriptor even when close reports a late error.
            handle, self.parent_fd = self.parent_fd, None
            os.close(handle)


class FailureDiagnostics:
    """Opt-in bounded metadata; never retain exception text or frame locals."""
    LABELS = frozenset(ORDINARY + tuple(f'cancel-success-race-{i:02}' for i in range(10)))
    PHASES = frozenset(('sampling', 'finalization', 'validation', 'cleanup', 'scenario'))
    OPERATIONS = frozenset((
        'lock-acquire', 'lock-release', 'observer-sample', 'result-observe', 'state-update',
        'observation-open', 'observation-serialize', 'observation-write', 'observation-close',
        'result-refresh', 'thread-start', 'thread-stop', 'thread-join', 'thread-alive',
        'watch-check', 'final-sample', 'scenario-failure', 'cleanup-failure',
        'diagnostic-write', 'diagnostic-metadata', 'diagnostic-overflow', 'evidence-export'))
    CATEGORIES = (PermissionError, FileNotFoundError, ProcessLookupError, InterruptedError,
                  OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError,
                  AssertionError, KeyboardInterrupt, SystemExit)

    def __init__(self, root):
        self.lock = threading.Lock()
        self.io_lock = threading.Lock()
        self.events = []
        self.incomplete = False
        self.omitted = 0
        self.sites = {}
        self.observer_copy = None
        self.stat_failure = None
        self.stat_copy = None
        self.cmdline_copy = None
        self.membership_copy = None
        self.registered_group_read_copy = None
        self.identity_copy = None
        self.identity_export_copy = None
        self.identity_projection = None
        self.identity_path = None
        self.identity_bytes = 0
        self.identity_pending = 0
        self.identity_sink_failed = False
        self.path = root / 'watch-first-failure.jsonl'
        info = root.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and
                stat.S_IMODE(info.st_mode) == 0o700, 'Diagnostic root is not private')
        handle = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(handle)
            self.identity = (info.st_dev, info.st_ino)
        finally:
            os.close(handle)
        for name in ('observe', '_stat', 'refresh', 'read_record', 'close'):
            self.sites[getattr(ResultWitness, name).__code__] = 'result.' + name
        for function in (main, wait_until, require, validate_scenario, validate_evidence,
                         validate_process_observation, write_json, export_evidence):
            self.sites[function.__code__] = 'qualification.' + function.__name__

    def register_observer(self, module, *, include_result_stat=False):
        # Only reviewed code objects are named. No frame values are inspected.
        self.observer_copy = getattr(module, 'copy_diagnostic', None)
        if include_result_stat:
            self.stat_failure = module.result_stat_failure
            self.stat_copy = module.copy_stat_failure
        self.cmdline_copy = getattr(module, 'copy_cmdline_read', None)
        self.membership_copy = getattr(module, 'copy_membership_read', None)
        self.registered_group_read_copy = getattr(module, 'copy_registered_group_read', None)
        for name in ('current_process', 'process_row', 'process_generation', 'snapshot', 'threads_are_quiescent'):
            self.sites[getattr(module, name).__code__] = 'observer.' + name
        self.sites[module.Observer.sample.__code__] = 'observer.sample'

    def register_identity_observer(self, module):
        """Keep numerical identity evidence private before publishing its aliases."""
        self.identity_copy = module.copy_identity_diagnostic
        self.identity_export_copy = module.copy_identity_export
        self.identity_projection = module.IdentityProjection()
        self.identity_path = self.path.with_name('observer-identities.private')
        handle = os.open(self.identity_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(handle)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and
                    stat.S_IMODE(info.st_mode) == 0o600, 'Identity diagnostic is not private')
            self.identity_file = (info.st_dev, info.st_ino)
        finally:
            os.close(handle)

    def _append_identity(self, record):
        # The .private suffix is deliberately outside export_evidence's inventory.
        # Aligned private/public views preserve the alias mapping only in this sink.
        try:
            require(not self.identity_sink_failed, 'Identity diagnostic storage previously failed')
            payload = (json.dumps(record, sort_keys=True) + '\n').encode('ascii')
            require(self.identity_bytes + len(payload) <= 4 * 1024 * 1024,
                    'Identity diagnostic storage bound exceeded')
            handle = os.open(self.identity_path,
                             os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                info = os.fstat(handle)
                require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and
                        stat.S_IMODE(info.st_mode) == 0o600 and
                        (info.st_dev, info.st_ino) == self.identity_file and
                        info.st_size == self.identity_bytes, 'Identity diagnostic file changed')
                while payload:
                    count = os.write(handle, payload)
                    require(count > 0, 'Identity diagnostic write made no progress')
                    self.identity_bytes += count
                    payload = payload[count:]
            finally:
                os.close(handle)
        except BaseException:
            # A partial record cannot safely be followed by another JSON line.
            self.identity_sink_failed = True
            raise

    def _metadata(self, error):
        sites = []
        frame = BaseException.__traceback__.__get__(error)
        for _ in range(32):
            if frame is None:
                break
            name = self.sites.get(frame.tb_frame.f_code)
            if name is not None:
                sites.append({'site': name, 'line': frame.tb_lineno})
            frame = frame.tb_next
        return sites

    def _record(self, label, phase, operation, error, propagation):
        category = next((kind.__name__ for kind in self.CATEGORIES if type(error) is kind),
                        'OSError' if isinstance(error, OSError) else 'OtherException')
        number = OSError.errno.__get__(error) if isinstance(error, OSError) else None
        if type(number) is not int or not 0 < number < 4096:
            number = None
        return dict(sequence=len(self.events) + 1, monotonic_ns=time.monotonic_ns(),
                    scenario=label if type(label) is str and label in self.LABELS else 'unknown',
                    phase=phase if phase in self.PHASES else 'unknown',
                    operation=operation if operation in self.OPERATIONS else 'unknown',
                    origin=('observer' if operation == 'observer-sample' else
                            'result' if operation in ('result-observe', 'result-refresh') else
                            'evidence' if operation.startswith('observation-') else
                            'diagnostic' if operation.startswith('diagnostic-') else
                            'thread' if operation.startswith(('thread-', 'lock-')) else
                            'cleanup' if phase == 'cleanup' else 'validation'),
                    thread='main' if threading.current_thread() is threading.main_thread() else 'watch',
                    category=category, errno=number, sites=[],
                    kind='initial' if not self.events else ('propagation' if propagation else 'secondary'),
                    first_sequence=1)

    def _append(self, record):
        payload = (json.dumps(record, sort_keys=True) + '\n').encode('ascii')
        handle = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
        try:
            info = os.fstat(handle)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and
                    stat.S_IMODE(info.st_mode) == 0o600 and
                    (info.st_dev, info.st_ino) == self.identity, 'Diagnostic identity changed')
            while payload:
                count = os.write(handle, payload)
                require(count > 0, 'Diagnostic write made no progress')
                payload = payload[count:]
        finally:
            os.close(handle)

    def capture(self, label, phase, operation, error, propagation=False, *, observer_source=None):
        # Record before I/O. Failure of this auxiliary sink must not replace
        # the exception already being propagated by the qualification.
        with self.lock:
            if len(self.events) >= 128:
                self.omitted += 1
                self.incomplete = True
                return
            record = self._record(label, phase, operation, error, propagation)
            self.events.append(record)
            records = [record]
            identity_record = None
            try:
                record['sites'] = self._metadata(error)
                if operation == 'result-observe' and self.stat_failure is not None:
                    failure = self.stat_failure(error)
                    if failure is not None:
                        record['stat_failure'] = failure
                if (observer_source is not None
                        and getattr(observer_source, 'diagnostics_enabled', False) is True):
                    require(operation == 'observer-sample' and self.observer_copy is not None,
                            'Primitive diagnostic projector is unavailable')
                    record['observer_detail'] = self.observer_copy(observer_source.diagnostic_failure(error))
                    read = getattr(error, 'cmdline_read', None)
                    if read is not None:
                        require(record['observer_detail']['operation'] == 'cmdline_read'
                                and self.cmdline_copy is not None, 'Unexpected native read diagnostic')
                        record['cmdline_read'] = self.cmdline_copy(read)
                    membership = getattr(error, 'membership_read', None)
                    if membership is not None:
                        if self.membership_copy is None:
                            raise ValueError('Membership diagnostic projector is unavailable')
                        record['membership_read'] = self.membership_copy(membership, record['observer_detail'])
                    rank = getattr(error, 'registered_group_read', None)
                    if rank is not None:
                        if self.registered_group_read_copy is None:
                            raise ValueError('Registered group read projector is unavailable')
                        record['registered_group_read'] = self.registered_group_read_copy(rank, record['observer_detail'])
                    if (not record['observer_detail']['complete']
                            or getattr(observer_source, 'diagnostics_incomplete', False) is True):
                        self.incomplete = True
                if (observer_source is not None
                        and getattr(observer_source, 'identity_diagnostics_enabled', False) is True):
                    require(operation == 'observer-sample' and self.identity_projection is not None,
                            'Identity diagnostic projector is unavailable')
                    private = self.identity_copy(observer_source.identity_failure(error))
                    public = self.identity_export_copy(self.identity_projection.project(private))
                    identity_record = dict(schema=2, scenario=record['scenario'],
                                           watch_sequence=record['sequence'],
                                           private_packet=private, public_packet=public)
                    self.identity_pending += 1
                    if not private['complete'] or not public['complete']:
                        self.incomplete = True
            except BaseException as metadata_error:
                self.incomplete = True
                if len(self.events) < 128:
                    secondary = self._record(label, phase, 'diagnostic-metadata', metadata_error, False)
                    self.events.append(secondary)
                    records.append(secondary)
                else:
                    self.omitted += 1
        # Never hold the registry lock across filesystem I/O. In particular,
        # join timeout reporting must not wait on a stuck observer's writer.
        if not self.io_lock.acquire(blocking=False):
            self.incomplete = True
            if identity_record is not None:
                with self.lock:
                    self.identity_pending -= 1
            return
        try:
            if identity_record is not None:
                try:
                    self._append_identity(identity_record)
                except BaseException as identity_error:
                    self.incomplete = True
                    self.identity_sink_failed = True
                    with self.lock:
                        if len(self.events) < 128:
                            secondary = self._record(label, phase, 'diagnostic-write', identity_error, False)
                            self.events.append(secondary)
                            records.append(secondary)
                        else:
                            self.omitted += 1
                else:
                    # No numerical packet enters the registry or its public snapshot.
                    with self.lock:
                        record['observer_identity_detail'] = identity_record['public_packet']
            for record in records:
                try:
                    self._append(record)
                except BaseException as sink_error:
                    self.incomplete = True
                    with self.lock:
                        if len(self.events) < 128:
                            self.events.append(self._record(label, phase, 'diagnostic-write', sink_error, False))
                        else:
                            self.omitted += 1
                    break
        finally:
            if identity_record is not None:
                with self.lock:
                    self.identity_pending -= 1
            self.io_lock.release()

    def snapshot(self):
        # A final copy must not wait on a failed observation thread or writer.
        if not self.lock.acquire(blocking=False):
            raise RuntimeError('Diagnostic registry is unavailable')
        try:
            events = []
            for row in self.events:
                copied = dict(row, sites=[dict(site) for site in row['sites']])
                if 'stat_failure' in row:
                    copied['stat_failure'] = self.stat_copy(row['stat_failure'])
                if 'observer_detail' in row:
                    require(self.observer_copy is not None, 'Primitive diagnostic projector is unavailable')
                    copied['observer_detail'] = self.observer_copy(row['observer_detail'])
                if 'cmdline_read' in row:
                    copied['cmdline_read'] = self.cmdline_copy(row['cmdline_read'])
                if 'membership_read' in row:
                    if self.membership_copy is None:
                        raise ValueError('Membership diagnostic projector is unavailable')
                    copied['membership_read'] = self.membership_copy(row['membership_read'], copied['observer_detail'])
                if 'registered_group_read' in row:
                    if self.registered_group_read_copy is None:
                        raise ValueError('Registered group read projector is unavailable')
                    copied['registered_group_read'] = self.registered_group_read_copy(
                        row['registered_group_read'], copied['observer_detail'])
                if 'observer_identity_detail' in row:
                    require(self.identity_export_copy is not None, 'Identity diagnostic projector is unavailable')
                    copied['observer_identity_detail'] = self.identity_export_copy(row['observer_identity_detail'])
                events.append(copied)
            return dict(schema=1, complete=not (self.incomplete or self.identity_pending),
                        omitted=self.omitted, events=events)
        finally:
            self.lock.release()


def check_leaf_frozen(label, expected):
    rows = (Path('/qualification/trials') / label / 'events').read_bytes().splitlines()
    require([line.split() for line in rows if line.split()[:1] == [b'frozen']] ==
            [[b'frozen', b'1' if expected else b'0']], 'Unconfirmed leaf freeze state')


def synchronized_sample(channel, label, observe):
    """Keep control of the leaf with the external launcher, even on a worker stall."""
    identity = leaf_identity(label)
    ticket = f" {label} {identity['device']} {identity['members']} {identity['events']} ".encode('ascii')
    ticket += os.urandom(16).hex().encode('ascii')
    check_leaf_frozen(label, False)
    with socket.socket(fileno=os.dup(channel.fileno())) as peer:
        peer.settimeout(2)

        def transition(command):
            request = command + ticket
            require(peer.send(request) == len(request) and peer.recv(len(request) + 1) == request,
                    'Unconfirmed sampling transaction')
            check_leaf_frozen(label, command == b'F')

        first = None
        try:
            transition(b'F')
            start = time.monotonic_ns()
            state = observe()
            stop = time.monotonic_ns()
            require(type(state.get('monotonic_ns')) is int and start <= state['monotonic_ns'] <= stop
                    and type(state.get('argv_exit_gaps')) is int and state['argv_exit_gaps'] == 0,
                    'Incomplete synchronized sample')
            check_leaf_frozen(label, True)
        except BaseException as error:
            first = error
            raise
        finally:
            try:
                transition(b'T')
            except BaseException as secondary:
                if first is None:
                    raise
                first.add_note('Sampling release was not confirmed.')
                raise first from secondary
    state['sample_interval_ns'] = [start, stop]
    return state


def retire_sampler(channel, label):
    """Revoke further requests even if the native observer still owns its lock."""
    with socket.socket(fileno=os.dup(channel.fileno())) as peer:
        peer.settimeout(3)
        peer.shutdown(socket.SHUT_WR)
        require(peer.recv(1) == b'', 'Incomplete sampling shutdown')
    check_leaf_frozen(label, False)


def check_sample_intervals(folder, label):
    """Reread even the intermediate samples before a synchronized trial can pass."""
    last = None
    prior = 0
    with (folder / (label + '.topology.jsonl')).open('rb') as stream:
        for number, line in enumerate(stream, 1):
            last = json.loads(line)
            validate_process_observation(last)
            span = last.get('sample_interval_ns')
            require(isinstance(span, list) and len(span) == 2 and all(type(t) is int for t in span)
                    and type(last.get('sample_number')) is int and last['sample_number'] == number
                    and prior <= span[0] <= last['monotonic_ns'] <= span[1]
                    and type(last.get('argv_exit_gaps')) is int and last['argv_exit_gaps'] == 0
                    and not last['url_in_argv'], 'Invalid synchronized sample')
            prior = span[1]
    final = json.loads((folder / (label + '.final-before-rescue.json')).read_bytes())
    require(last is not None and last == {k: v for k, v in final.items()
                                         if k not in ('scope_label', 'terminal_populated')},
            'Missing synchronized terminal sample')
    check_leaf_frozen(label, False)


@contextmanager
def driver_action(watch):
    """Serialize external actions with sampling, without holding the lock for the response."""
    if getattr(watch, 'channel', None) is None:
        yield
        return
    require(watch.lock.acquire(timeout=3), 'Sampling transaction did not finish')
    try:
        watch.check()
        check_leaf_frozen(watch.label, False)
        yield
    finally:
        watch.lock.release()


class Watch:
    """Keep observing the inherited marker, including between driver waits."""
    def __init__(self, observer, path, result, *, channel=None):
        self.channel = channel
        self.sample_number = 0
        self.observer = observer
        self.result = result
        self.path = path
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.error = None
        self.last = None
        self.diagnostics = DIAGNOSTICS
        self.label = path.name.removesuffix('.topology.jsonl')
        self.context = threading.local()
        self.thread = threading.Thread(target=self.run, daemon=True)
        try:
            self.thread.start()
        except BaseException as error:
            self.diagnose('thread-start', error)
            try:
                self.stop_after_failed_start()
            except BaseException as secondary:
                raise error from secondary
            raise

    def stop_after_failed_start(self):
        """Stop an untransferred sampler without taking a terminal sample."""
        self.stop.set()
        # A thread that has not entered run() yet sees stop before its first sample.
        if self.thread.is_alive():
            self.thread.join(timeout=10)
            require(not self.thread.is_alive(), 'Observer thread did not stop')

    def diagnose(self, operation, error, propagation=False):
        if self.diagnostics is not None:
            try:
                if operation == 'observer-sample':
                    self.diagnostics.capture(self.label, getattr(self.context, 'phase', 'sampling'),
                                             operation, error, propagation,
                                             observer_source=self.observer)
                else:
                    self.diagnostics.capture(self.label, getattr(self.context, 'phase', 'sampling'),
                                             operation, error, propagation)
            except BaseException:
                # An unavailable diagnostic cannot replace the real exception
                # or establish successful qualification.
                self.diagnostics.incomplete = True

    def sample(self):
        operation, captured = 'lock-acquire', None
        try:
            with self.lock:
                if self.error is not None:
                    captured = self.error
                    raise captured
                try:
                    operation = 'observer-sample'
                    read = partial(self.observer.sample, result_engine=PROJECT / 'src/download-video.sh',
                                   admitted_result=self.result.result_path if self.result.parent_fd is not None else None)
                    state = read() if self.channel is None else synchronized_sample(self.channel, self.label, read)
                    if self.channel is not None:
                        self.sample_number += 1
                        state['sample_number'] = self.sample_number
                    if self.diagnostics is not None:
                        try:
                            if (getattr(self.observer, 'diagnostics_enabled', False) is True
                                    and self.observer.diagnostics_incomplete):
                                self.diagnostics.incomplete = True
                        except BaseException:
                            self.diagnostics.incomplete = True
                    operation = 'result-observe'
                    result = self.result.observe(state)
                    # Only the in-process witness consumes generation-bound private candidates.
                    state.pop('result_candidates')
                    operation = 'state-update'
                    state.update(result)
                    self.last = state
                    operation = 'observation-open'
                    stream = self.path.open('a')
                    try:
                        operation = 'observation-serialize'
                        payload = json.dumps(state) + '\n'
                        operation = 'observation-write'
                        stream.write(payload)
                    except BaseException as error:
                        self.diagnose(operation, error)
                        captured = error
                        raise
                    finally:
                        operation = 'observation-close'
                        try:
                            stream.close()
                        except BaseException as secondary:
                            if captured is None:
                                raise
                            self.diagnose(operation, secondary)
                            raise captured from secondary
                    operation = 'lock-release'
                except BaseException as error:
                    if error is not captured:
                        self.diagnose(operation, error)
                        captured = error
                    # check() reads without this lock. Publish the refusal only
                    # after its primary diagnostic, before any next sample.
                    if isinstance(error, Exception) and self.error is None:
                        self.error = error
                    raise
                finally:
                    operation = 'lock-release'
            return state
        except BaseException as error:
            if error is not captured:
                self.diagnose(operation, error)
            raise

    def run(self):
        while not self.stop.is_set():
            try:
                self.sample()
            except Exception as error:
                if self.error is None:
                    self.error = error
                return
            self.stop.wait(.05)

    def check(self):
        try:
            if self.error is not None:
                raise ValueError('Continuous process observation failed') from self.error
        except BaseException as error:
            self.diagnose('watch-check', error, propagation=True)
            raise

    def result_state(self):
        operation, captured = 'lock-acquire', None
        try:
            with self.lock:
                if self.error is not None:
                    captured = self.error
                    raise captured
                try:
                    operation = 'result-refresh'
                    state = self.result.refresh()
                except BaseException as error:
                    self.diagnose(operation, error)
                    captured = error
                    if isinstance(error, Exception):
                        self.error = error
                    raise
                finally:
                    operation = 'lock-release'
            return state
        except BaseException as error:
            if error is not captured:
                self.diagnose(operation, error)
            raise

    def finish(self):
        previous = getattr(self.context, 'phase', 'sampling')
        self.context.phase = 'finalization'
        operation = 'thread-stop'
        try:
            self.stop.set()
            operation = 'thread-join'
            self.thread.join(timeout=10)
            operation = 'thread-alive'
            require(not self.thread.is_alive(), 'Observer thread did not stop')
            operation = 'watch-check'
            self.check()
            # This read begins after the caller collected the GUI exit status.
            operation = 'final-sample'
            return self.sample()
        except BaseException as error:
            self.diagnose(operation, error, propagation=operation in ('watch-check', 'final-sample'))
            raise
        finally:
            self.context.phase = previous

    def result_after_fault(self):
        """Read only through an already owned parent, without waiting for a failed sampler."""
        if not self.lock.acquire(blocking=False):
            return 'unknown'
        try:
            if self.result.parent_fd is None:
                return 'parent-not-acquired'
            return 'record-absent' if self.result.read_record() is None else 'record-verified'
        finally:
            self.lock.release()


def child_observation(process):
    """Poll the GUI's owned Popen once, keeping an unavailable status explicit."""
    try:
        status = process.poll()
    except (OSError, ValueError):
        return dict(state='unknown', status=None)
    return dict(state='running' if status is None else 'exited', status=status)


def fault_before_rescue(label, process, watch):
    child = child_observation(process)
    try:
        result = watch.result_after_fault() if watch is not None else 'parent-not-acquired'
    except (OSError, ValueError):
        result = 'unknown'
    return dict(schema=1, qualifying=False, scope_label=label, phase='before-rescue',
                monotonic_ns=time.monotonic_ns(), child=child, result=result)


def validate_fault_measurement(packet, label, phase):
    fields = {'schema', 'qualifying', 'scope_label', 'phase', 'monotonic_ns', 'child'}
    if phase == 'before-rescue':
        fields.add('result')
        require(packet.get('result') in ('parent-not-acquired', 'unknown', 'record-absent', 'record-verified'),
                'Invalid result measurement after failure')
    require(set(packet) == fields and type(packet['schema']) is int and packet['schema'] == 1 and
            packet['qualifying'] is False and packet['scope_label'] == label and packet['phase'] == phase and
            type(packet['monotonic_ns']) is int and packet['monotonic_ns'] > 0, 'Invalid failure measurement')
    child = packet['child']
    require(isinstance(child, dict) and set(child) == {'state', 'status'} and
            ((child['state'] in ('running', 'unknown') and child['status'] is None) or
             (child['state'] == 'exited' and type(child['status']) is int and -signal.NSIG < child['status'] <= 255)),
            'Invalid owned GUI measurement')


def read_fault_measurement(path, label, phase):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        require(stat.S_ISREG(os.fstat(fd).st_mode), 'Invalid failure measurement file')
        payload = stream.read(1025)
    require(0 < len(payload) <= 1024, 'Oversized or empty failure measurement')
    packet = json.loads(payload)
    if phase == 'rescue-attempt':
        require(isinstance(packet, dict) and set(packet) == {'event', 'label', 'monotonic_ns'} and
                packet['event'] == 'failure-before-rescue' and packet['label'] == label and
                type(packet['monotonic_ns']) is int and packet['monotonic_ns'] > 0, 'Invalid rescue marker')
    else:
        validate_fault_measurement(packet, label, phase)
    return packet


def wait_after_progress_cancel(process, cancel_child, watch, first, label, closure_ns, observed):
    """Use only the original shutdown budget and the owned child after a confirmed remux Cancel."""
    cause = first.__cause__
    detail = getattr(cause, 'detail', None)
    if (cancel_child is not process or not isinstance(cause, OSError) or cause is not watch.error or
            cause is not watch.observer.error or getattr(cause, 'origin', None) != 'native' or
            cause.errno != errno.ESRCH or not isinstance(detail, dict) or detail.get('complete') is not True or
            detail.get('errno') != errno.ESRCH or detail.get('operation') != 'cmdline_read' or
            detail.get('phase') != 'sample' or detail.get('source') != 'registered'):
        return
    try:
        events = observed()
        mapped = [event for event in events if event.get('event') == 'window-mapped']
        validate_progress_cancel(dict(label=label, events=events, closure_ns=closure_ns), mapped,
                                 observed_through_ns=time.monotonic_ns())
        remaining_ns = closure_ns + 10_000_000_000 - time.monotonic_ns()
        if remaining_ns > 0:
            process.wait(timeout=remaining_ns / 1_000_000_000)
    except BaseException as secondary:
        # Keep the watch wrapper, its native cause and positive findings intact for finalization.
        first.add_note('Passive child observation: ' + type(secondary).__name__)


def wait_until(predicate, message, watch=None, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if watch:
            watch.check()
        result = predicate()
        if result:
            return result
        time.sleep(.02)
    raise ValueError(message)


def decoded_hash(path, ffmpeg):
    data = subprocess.check_output([ffmpeg, '-v', 'error', '-nostdin', '-i', str(path),
                                    '-map', '0:v:0', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                                   timeout=20, stderr=subprocess.PIPE)
    require(bool(data), 'Media decoder returned no video frames')
    require(len(data) % (FIXTURE_FRAME_WIDTH * FIXTURE_FRAME_HEIGHT * 3) == 0,
            'Media decoder returned an incomplete RGB frame')
    return hashlib.sha256(data).hexdigest()


def prepare_runtime(root, shared):
    real = os.environ.get('YTDLP_REAL_BINARY')
    asset = 'yt-dlp_linux'
    installed = Path.home() / '.local/share/yt-dlp-aria2-downloader/runtime/yt-dlp/current' / asset
    if not real:
        real = str(installed.resolve()) if installed.is_file() else shutil.which('yt-dlp')
    deno = shutil.which('deno')
    require(real and deno, 'Real yt-dlp and Deno are required')
    # Probe and run a copied executable under the private HOME; no personal
    # preferences, plugin directories or runtime updater are exercised.
    target = root / 'real-yt-dlp'
    shutil.copy2(real, target)
    version = subprocess.check_output([str(target), '--ignore-config', '--no-plugin-dirs', '--version'],
                                      text=True, env=shared, timeout=20).strip()
    deno_version = subprocess.check_output([deno, '--version'], text=True, env=shared,
                                           timeout=20).split()[1]
    require(version and '/' not in version and deno_version and '/' not in deno_version,
            'Invalid runtime version')
    runtime = root / 'data/yt-dlp-aria2-downloader/runtime'
    yt_dir, deno_dir = runtime / 'yt-dlp' / version, runtime / 'deno' / deno_version
    yt_dir.mkdir(parents=True, mode=0o700)
    deno_dir.mkdir(parents=True, mode=0o700)
    shutil.copy2(deno, deno_dir / 'deno')
    (yt_dir.parent / 'current').symlink_to(version)
    (deno_dir.parent / 'current').symlink_to(deno_version)
    shim = yt_dir / asset
    shim.write_text('''#!/usr/bin/python3
import os, sys
args = sys.argv[1:]
if '--batch-file' in args:
    index = args.index('--batch-file'); del args[index:index+2]
    args += ['--load-info-json', os.environ['FIXTURE_SEED']]
os.execv(os.environ['FIXTURE_REAL_YTDLP'], [os.environ['FIXTURE_REAL_YTDLP'], *args])
''')
    shim.chmod(0o700)
    shared['FIXTURE_REAL_YTDLP'] = str(target)
    write_json(root / 'tools.json', dict(yt_dlp=version, deno=deno_version,
                                       yt_dlp_sha256=hashlib.sha256(target.read_bytes()).hexdigest()))


def make_media_handler(routes, active, event_log):
    """Resolve exact HTTP targets to trusted, preconstructed fixture records."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            # Request data selects a prepared record; filenames and labels
            # come exclusively from fixture preparation, never from the URL.
            route = routes.get(self.path)
            if route is None:
                self.send_error(404)
                return
            label, source, gate, failure_path, fail_http = route
            if fail_http:
                with event_log.open('a') as stream:
                    stream.write(json.dumps(dict(event='http-error-response', label=label,
                                                 monotonic_ns=time.monotonic_ns(), status=404)) + '\n')
                self.send_error(404)
                return
            content = source.read_bytes()
            start = 0
            if self.headers.get('Range'):
                start = int(self.headers['Range'].split('=')[1].split('-')[0])
            self.send_response(206 if start else 200)
            self.send_header('Content-Length', str(len(content) - start))
            self.send_header('Content-Type', 'video/mp4')
            self.send_header('Accept-Ranges', 'bytes')
            if start:
                self.send_header('Content-Range', f'bytes {start}-{len(content)-1}/{len(content)}')
            self.end_headers()
            try:
                prefix = min(256 * 1024, (len(content) - start) // 2)
                self.wfile.write(content[start:start + prefix])
                self.wfile.flush()
                active.add(label)
                if not gate.wait(30):
                    write_json(failure_path, {'barrier_timeout': True})
                    return
                self.wfile.write(content[start + prefix:])
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                active.discard(label)

    return Handler


def leaf_identity(label):
    leaf = Path('/qualification/trials') / label
    members, events = ((leaf / name).stat() for name in ('members', 'events'))
    require(members.st_dev == events.st_dev, 'Application leaf device mismatch')
    return dict(device=members.st_dev, members=members.st_ino, events=events.st_ino)


def wait_empty_leaf(label, timeout=5):
    leaf = Path('/qualification/trials') / label
    start = time.monotonic_ns()
    while True:
        populated = application_leaf_populated(label)
        members = (leaf / 'members').read_bytes()
        if not populated and members == b'':
            return dict(terminal_populated=False, members_bytes=0, elapsed_ns=time.monotonic_ns() - start)
        require(time.monotonic_ns() - start < timeout * 1_000_000_000,
                'Application leaf confinement could not be confirmed')
        time.sleep(0.025)


@contextmanager
def trial_resource(resource, phase, record_failure):
    """Report each release failure while preserving a prior worker or cleanup exception."""
    with ExitStack() as owner:
        value = owner.enter_context(resource)
        body_failed = True
        try:
            yield value
            body_failed = False
        finally:
            try:
                owner.close()
            except (Exception, KeyboardInterrupt) as error:
                record_failure(phase, error)
                if not body_failed:
                    raise


def stage_trial_observer(fixtures):
    """Seed the worker's private /tmp with only the checked executable, never a shared inode."""
    builder = load_module('trial_observer_build', 'observer_build.py')
    binary = builder.observer_binary()
    require(binary.resolve(strict=True) == binary, 'Unexpected observer cache link')
    relative = binary.relative_to('/tmp')
    parent = fixtures
    for name in relative.parts[:-1]:
        parent = parent / name
        parent.mkdir(mode=0o700)
    target = parent / binary.name
    with binary.open('rb') as source, target.open('xb+') as staged:
        shutil.copyfileobj(source, staged)
        source.seek(0)
        staged.seek(0)
        require(hashlib.file_digest(source, 'sha256').digest() == hashlib.file_digest(staged, 'sha256').digest(),
                'Incomplete private observer copy')
        os.fchmod(staged.fileno(), 0o700)


def isolated_trial(label, admission, output, options, campaign, acquire, *, channel=None):
    # The outer namespace already owns its display endpoint, filtered environment
    # and read-only candidate. Shadow all writable fixture roots for each trial.
    staging = acquire(tempfile.TemporaryDirectory(prefix='zenity-worker-', dir='/tmp'), 'worker-staging-close')
    base = Path(staging)
    work = base / 'work'
    work.mkdir(mode=0o700)
    for name in ('home', 'config', 'state', 'data', 'cache', 'runtime', 'fixtures', 'var-tmp', 'record'):
        (work / name).mkdir(mode=0o700)
    stage_trial_observer(work / 'fixtures')
    output.mkdir(mode=0o700)
    command = ['/usr/bin/bwrap', '--unshare-user', '--unshare-pid', '--as-pid-1',
               '--new-session', '--die-with-parent', '--cap-drop', 'ALL', '--dev-bind', '/', '/',
               '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/run', '--bind', str(work), '/work',
               '--bind', str(work / 'fixtures'), '/tmp', '--perms', '01777', '--dir', '/tmp/.X11-unix',
               '--bind', str(work / 'var-tmp'), '/var/tmp', '--bind', str(output), '/work/record',
               '--', sys.executable, '-IB', str(Path(__file__).resolve()), '--isolated-trial', label,
               '--campaign-id', campaign, '--evidence-dir', '/work/record/export', *options]
    sender, receiver = socket.socketpair(type=socket.SOCK_SEQPACKET)
    sender = acquire(sender, 'worker-sender-close')
    receiver = acquire(receiver, 'worker-receiver-close')
    packet = label.encode('ascii')
    fds = [admission.fileno()]
    if channel is not None:
        packet = b'S1 ' + packet
        fds.append(channel.fileno())
    require(socket.send_fds(sender, [packet], fds) == len(packet),
            'Incomplete worker admission')
    # The parent records this waited status before closing the sockets and staging.
    return subprocess.run(command, stdin=receiver, timeout=300).returncode


def validate_worker_terminal(terminal, label, errors):
    require(isinstance(terminal, dict) and terminal.get('scope_label') == label,
            'Invalid original terminal observation')
    phases = {entry['phase'] for entry in errors}
    if 'terminal_populated' in terminal:
        require(type(terminal['terminal_populated']) is bool and terminal['terminal_populated'] ==
                ('Application cgroup occupied before rescue.' in phases), 'Inconsistent terminal cgroup state')
    else:
        require('Terminal cgroup observation failed.' in phases and
                terminal.get('observation_complete') is False, 'Missing terminal cgroup fault')
    if 'observation_complete' not in terminal or 'monotonic_ns' in terminal:
        validate_process_observation(terminal)
        require(bool(terminal['url_in_argv']) == ('Terminal URL argument exposure.' in phases),
                'Inconsistent terminal privacy finding')
        require('observation_complete' not in terminal or
                (terminal['observation_complete'] is False and 'Terminal cgroup observation failed.' in phases),
                'Invalid terminal completeness claim')
        return
    require(terminal['observation_complete'] is False and
            terminal.keys() <= {'scope_label', 'observation_complete', 'terminal_populated', 'url_in_argv'} and
            'Terminal process observation failed.' in phases, 'Missing terminal process fault')
    if 'url_in_argv' in terminal:
        require(isinstance(terminal['url_in_argv'], list) and terminal['url_in_argv'] and
                'URL argument exposure in incomplete observation.' in phases and
                all(isinstance(identity, list) and len(identity) == 2 and
                    type(identity[0]) is int and 0 < identity[0] <= (1 << 32) - 1 and
                    type(identity[1]) is int and 0 <= identity[1] <= (1 << 64) - 1
                    for identity in terminal['url_in_argv']), 'Invalid incomplete privacy finding')
    else:
        require('URL argument exposure in incomplete observation.' not in phases,
                'Missing confirmed privacy finding')


def read_worker(output, label, scenario, campaign, source, leaf, code):
    summary = json.loads((output / 'summary.json').read_bytes())
    require(summary.get('scope') == 'trial' and type(summary.get('schema')) is int and summary['schema'] == 1 and
            type(summary.get('passed')) is bool and code == (0 if summary['passed'] else 1),
            'Missing or inconsistent trial verdict')
    witness = json.loads((output / 'trial-identity.json').read_bytes())
    require(witness['label'] == label and witness['campaign'] == campaign and witness['leaf'] == leaf and
            type(witness['pid_namespace']) is int and witness['pid_namespace'] > 0 and
            witness['pid_namespace'] != Path('/proc/self/ns/pid').stat().st_ino
            and json.loads((output / 'source-identity.json').read_bytes()) == source,
            'Trial source, namespace or admission mismatch')
    terminal = json.loads((output / (label + '.final-before-rescue.json')).read_bytes())
    validate_worker_terminal(terminal, label, summary['errors'])
    before = output / (label + '.fault-before-rescue.json')
    after = output / (label + '.after-rescue.json')
    marker = output / (label + '.rescue.json')
    if summary['passed']:
        require(not any(p.exists(follow_symlinks=False) for p in (before, marker, after)),
                'Passing trial contains failure or rescue measurements')
        require(len(summary['scenarios']) == 1 and not summary['errors'] and summary['failure'] is None,
                'Invalid passing trial evidence')
        row = summary['scenarios'][0]
        require((row['label'], row['scenario']) == (label, scenario), 'Trial result was misattributed')
        validate_scenario(row)
        for event in row['events']:
            if 'screenshot' in event:
                image = output / event['screenshot']
                require(image.parent == output and image.suffix == '.ppm' and image.is_file() and
                        not image.is_symlink() and hashlib.sha256(image.read_bytes()).hexdigest() ==
                        event['screenshot_sha256'], 'Invalid exported window evidence')
        validate_process_observation(terminal)
        require(terminal['terminal_populated'] is False and terminal['live'] == {} and
                not terminal['url_in_argv'] and type(terminal['argv_exit_gaps']) is int and
                terminal['argv_exit_gaps'] >= 0 and all(terminal[key] is row[key]
                for key in ('result_published', 'result_discovered')), 'Invalid exported terminal evidence')
        return row
    errors = summary['errors']
    allowed = {'Scenario qualification failed.', 'Terminal process observation failed.',
               'Application cgroup occupied before rescue.', 'Terminal cgroup observation failed.',
               'URL argument exposure in incomplete observation.', 'Terminal URL argument exposure.',
               'Rescue observation is incomplete.', 'Live process residue before rescue.',
               'Direct child remained alive before rescue.', 'First-failure diagnostic recorded an error.'}
    require(errors and summary['failure'] == errors[0]['phase'] and
            all(entry.get('category') in ('ValueError', 'AssertionError') for entry in errors
                if entry['phase'] == 'Scenario qualification failed.') and
            all(entry['phase'] in allowed and entry.get('category') not in
                ('InterruptedError', 'KeyboardInterrupt', 'SystemExit') for entry in errors),
            'Trial interruption or infrastructure failure')
    phases = {e['phase'] for e in errors}
    attempted = marker.exists(follow_symlinks=False)
    require(attempted or not phases.intersection({'Live process residue before rescue.',
                                                 'Direct child remained alive before rescue.'}), 'Missing rescue marker')
    require(attempted == after.exists(follow_symlinks=False), 'Incomplete rescue evidence')
    if attempted or before.exists(follow_symlinks=False) or 'Terminal process observation failed.' in phases:
        measurement = read_fault_measurement(before, label, 'before-rescue')
    if attempted:
        action = read_fault_measurement(marker, label, 'rescue-attempt')
        subsequent = read_fault_measurement(after, label, 'after-rescue')
        require(measurement['monotonic_ns'] <= action['monotonic_ns'] <= subsequent['monotonic_ns'],
                'Unordered rescue observations')
    return None


class WorkerFailureTrace:
    """Append bounded diagnostic checkpoints in the fresh per-worker export."""
    PHASES = frozenset(('finish-observer', 'close-admissions', 'close-utilities', 'release-gates',
                        'close-server', 'close-session', 'rescue-attempt', 'export'))
    LIMIT = 16384
    NAME = 'worker-progress.jsonl'

    def __init__(self, evidence, campaign, label):
        require(type(campaign) is str and re.fullmatch('[0-9a-f]{32}', campaign) and
                type(label) is str and label in FailureDiagnostics.LABELS, 'Invalid worker diagnostic admission')
        self.label = label
        self.path = evidence / self.NAME
        self.identity = None
        self.size = 0
        self.broken = False
        self.failed = False
        self._append(dict(event='admitted', schema=1, qualifying=False, campaign=campaign, label=label))
        require(not self.broken, 'Worker diagnostic admission could not be written')

    def _append(self, record):
        if self.broken:
            return
        try:
            data = (json.dumps(dict(record, at_ns=time.monotonic_ns()), separators=(',', ':')) + '\n').encode('ascii')
            require(self.size + len(data) <= self.LIMIT, 'Worker diagnostic exceeds bound')
            flags = os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
            if self.identity is None:
                flags |= os.O_CREAT | os.O_EXCL
            with ExitStack() as held:
                fd = os.open(self.path, flags, 0o600)
                held.callback(os.close, fd)
                info = os.fstat(fd)
                identity = (info.st_dev, info.st_ino)
                require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and
                        stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1 and
                        info.st_size == self.size and (self.identity is None or self.identity == identity),
                        'Worker diagnostic identity changed')
                self.identity = identity
                while data:
                    written = os.write(fd, data)
                    require(type(written) is int and 0 < written <= len(data), 'Worker diagnostic write failed')
                    self.size += written
                    data = data[written:]
        except (OSError, ValueError):
            # The authoritative verdict and all subsequent cleanup still run.
            self.broken = True

    def failure(self, scenario_failure, error):
        if self.failed:
            return
        self.failed = True
        category = next((cls.__name__ for cls in FailureDiagnostics.CATEGORIES if type(error) is cls),
                        'OSError' if isinstance(error, OSError) else 'OtherException')
        number = OSError.errno.__get__(error) if isinstance(error, OSError) else None
        lines = []
        frame = BaseException.__traceback__.__get__(error) if isinstance(error, BaseException) else None
        for _ in range(32):
            if frame is None:
                break
            if frame.tb_frame.f_code.co_filename == __file__:
                lines.append(frame.tb_lineno)
            frame = frame.tb_next
        self._append(dict(event='first-failure', origin='scenario' if scenario_failure else 'cleanup',
                         category=category, errno=number if type(number) is int and 0 < number < 4096 else None,
                         lines=lines))

    def phase(self, name):
        if self.failed:
            if type(name) is not str or name not in self.PHASES:
                self.broken = True
                return
            self._append(dict(event='cleanup', phase=name))

    def measurement(self, packet):
        if self.failed:
            try:
                require(isinstance(packet, dict) and packet.get('phase') in ('before-rescue', 'after-rescue'),
                        'Invalid worker measurement')
                validate_fault_measurement(packet, self.label, packet['phase'])
            except (TypeError, ValueError, KeyError):
                self.broken = True
                return
            self._append(dict(event='measurement', packet=packet))

    def terminal(self, populated, state, known_exposures):
        if not self.failed:
            return
        gaps = state.get('argv_exit_gaps') if type(state) is dict else None
        findings = state.get('url_in_argv') if type(state) is dict else None
        if type(findings) is list:
            count = len(findings)
        elif type(known_exposures) in (set, frozenset, tuple, list) and known_exposures:
            count = len(known_exposures)
        else:
            count = None
        self._append(dict(event='terminal', populated=populated if type(populated) is bool else None,
                          argv_exit_gaps=gaps if type(gaps) is int and 0 <= gaps < 2**64 else None,
                          exposure_count=count))


def read_worker_progress(output, campaign, label):
    """Accept only a closed prefix; never copy unvalidated worker bytes to the campaign."""
    result = dict(qualifying=False, state='absent', records=[])
    try:
        with ExitStack() as stack:
            directory = os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, directory)
            parent = os.fstat(directory)
            require(parent.st_uid == os.getuid() and stat.S_IMODE(parent.st_mode) == 0o700,
                    'Invalid worker diagnostic directory')
            fd = os.open(WorkerFailureTrace.NAME, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600 and
                    info.st_uid == os.getuid() and info.st_nlink == 1 and
                    info.st_size > 0, 'Invalid diagnostic file')
            payload = bytearray()
            while len(payload) <= WorkerFailureTrace.LIMIT:
                chunk = os.read(fd, WorkerFailureTrace.LIMIT + 1 - len(payload))
                if not chunk:
                    break
                payload.extend(chunk)
        short = len(payload) != info.st_size or len(payload) > WorkerFailureTrace.LIMIT
        payload = payload[:WorkerFailureTrace.LIMIT]
        first = False
        last_ns = 0
        categories = {cls.__name__ for cls in FailureDiagnostics.CATEGORIES} | {'OtherException'}
        def unique(pairs):
            values = dict(pairs)
            require(len(pairs) == len(values), 'Duplicate worker diagnostic field')
            return values
        for i, line in enumerate(payload.splitlines(keepends=True)):
            require(line.endswith(b'\n') and i < 32, 'Incomplete or excessive worker diagnostics')
            row = json.loads(line, object_pairs_hook=unique)
            require(isinstance(row, dict), 'Invalid worker diagnostic row')
            timestamp = row.pop('at_ns', None)
            require(type(timestamp) is int and last_ns <= timestamp <= 2**63 - 1 and timestamp > 0,
                    'Invalid worker diagnostic clock')
            last_ns = timestamp
            event = row.get('event')
            if i == 0:
                require(row == dict(event='admitted', schema=1, qualifying=False, campaign=campaign, label=label)
                        and type(row['schema']) is int and row['qualifying'] is False,
                        'Wrong worker diagnostic admission')
            elif event == 'first-failure' and not first:
                require(set(row) == {'event', 'origin', 'category', 'errno', 'lines'} and
                        row['origin'] in ('scenario', 'cleanup') and row['category'] in categories and
                        (row['errno'] is None or type(row['errno']) is int and 0 < row['errno'] < 4096) and
                        isinstance(row['lines'], list) and len(row['lines']) <= 32 and
                        all(type(n) is int and 0 < n < 1_000_000 for n in row['lines']),
                        'Invalid worker diagnostic failure')
                first = True
            elif first and event == 'cleanup':
                require(set(row) == {'event', 'phase'} and row['phase'] in WorkerFailureTrace.PHASES,
                        'Invalid worker diagnostic phase')
            elif first and event == 'terminal':
                require(set(row) == {'event', 'populated', 'argv_exit_gaps', 'exposure_count'} and
                        (row['populated'] is None or type(row['populated']) is bool) and
                        all(n is None or type(n) is int and 0 <= n <= 2**64 - 1
                            for n in (row['argv_exit_gaps'], row['exposure_count'])),
                        'Invalid terminal worker diagnostic')
            elif first and event == 'measurement':
                require(set(row) == {'event', 'packet'} and isinstance(row['packet'], dict)
                        and row['packet'].get('phase') in ('before-rescue', 'after-rescue'),
                        'Invalid worker diagnostic measurement')
                validate_fault_measurement(row['packet'], label, row['packet']['phase'])
            else:
                raise ValueError('Unexpected worker diagnostic row')
            result['records'].append(dict(row, at_ns=timestamp))
        result['state'] = 'incomplete' if short else 'available'
    except FileNotFoundError:
        return result
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        result['state'] = 'incomplete'
    return result


def recover_worker_failure(output, campaign, label, leaf):
    """Collect the surviving checkpoint and independently sample the original leaf after failure."""
    result = dict(qualifying=False)
    try:
        result['worker_progress'] = read_worker_progress(output, campaign, label)
    except (OSError, ValueError):
        result['worker_progress'] = dict(qualifying=False, state='unavailable', records=[])
    try:
        require(leaf_identity(label) == leaf, 'Recovery leaf changed')
        populated = application_leaf_populated(label)
        with (Path('/qualification/trials') / label / 'members').open('rb') as stream:
            info = os.fstat(stream.fileno())
            require((info.st_dev, info.st_ino) == (leaf['device'], leaf['members']), 'Wrong recovery members')
            has_members = bool(stream.read(1))
        require(leaf_identity(label) == leaf, 'Recovery leaf identity changed')
        result['leaf_after_failure'] = dict(state='observed', populated=populated, members_present=has_members)
    except (OSError, ValueError):
        result['leaf_after_failure'] = dict(state='unavailable')
    return result


def isolated_campaign(args, resources, evidence):
    ADMISSION_EVENTS.clear()
    campaign = os.urandom(16).hex()
    labels = [label for _, label in MATRIX]
    verdicts = [dict(label=label, verdict='unexecuted') for label in labels]
    rows = []
    summary = dict(schema=1, scope='campaign', campaign=campaign, passed=False,
                   failure=None, first_failed_trial=None, scenarios=rows, trials=verdicts)
    cleanup_failures: list[dict[str, str]] = []

    def record_cleanup_failure(phase: str, error: BaseException):
        fault = dict(phase=phase, category=type(error).__name__)
        cleanup_failures.append(fault)
        return fault

    step = 'admissions'
    try:
        channels = {}
        synchronized = getattr(args, 'synchronized_samples', False) is True
        admissions = trial_admissions(labels, resources, **({'channels': channels} if synchronized else {}))
        source = source_identity()
        original = {label: leaf_identity(label) for label in labels}
        manifest = dict(campaign=campaign, source=source, admissions=[
            dict(label=label, **original[label]) for label in labels])
        write_json(evidence / 'campaign-manifest.json', manifest)
        options = ['--' + key.replace('_', '-') for key in
                   ('watch_diagnostics', 'observer_diagnostics', 'observer_identity_diagnostics')
                   if getattr(args, key)]
        if synchronized:
            options.append('--synchronized-samples')
            summary['sampling'] = 'synchronized-v1'
        for (scenario, label), verdict in zip(MATRIX, verdicts, strict=True):
            step = 'initial-confinement'
            wait_empty_leaf(label)
            if synchronized:
                check_leaf_frozen(label, False)
            require(leaf_identity(label) == original[label], 'Application leaf changed before admission')
            output = evidence / label
            verdict['verdict'] = 'failed'
            write_json(evidence / 'summary.json', summary)
            step = 'worker'
            with ExitStack() as trial:
                def acquire(resource, phase):
                    return trial.enter_context(trial_resource(resource, phase, record_cleanup_failure))

                admission = acquire(admissions.pop(label), 'admission-close')
                extra = {'channel': acquire(channels.pop(label), 'admission-close')} if synchronized else {}
                code = isolated_trial(label, admission, output, options, campaign, acquire, **extra)
                verdict['code'] = code
                if code and summary['first_failed_trial'] is None:
                    summary['first_failed_trial'] = dict(label=label, code=code)
                step = 'trial-cleanup'
            step = 'post-rescue-confinement'
            verdict['confinement'] = wait_empty_leaf(label)
            if synchronized:
                check_leaf_frozen(label, False)
            require(leaf_identity(label) == original[label], 'Application leaf changed during trial')
            step = 'worker-evidence'
            row = read_worker(output / 'export', label, scenario, campaign, source, original[label], code)
            if row is None and summary['first_failed_trial']['label'] == label:
                summary['first_failed_trial']['report'] = f'{label}/export/summary.json'
            if row is not None:
                if synchronized:
                    check_sample_intervals(output / 'export', label)
                rows.append(row)
                verdict['verdict'] = 'passed'
            write_json(evidence / 'summary.json', summary)
        step = 'final-identity'
        require(source_identity() == source, 'Candidate source changed during qualification')
        step = 'matrix'
        require(all(verdict['verdict'] == 'passed' for verdict in verdicts), 'One or more graphical trials failed')
        validate_evidence(dict(schema=1, scenarios=rows))
        summary['passed'] = True
    except (Exception, KeyboardInterrupt) as error:
        failure_phase = cleanup_failures[0]['phase'] if step == 'trial-cleanup' and cleanup_failures else step
        summary['failure'] = dict(phase=failure_phase, category=type(error).__name__)
        if step in ('worker', 'trial-cleanup', 'worker-evidence', 'post-rescue-confinement'):
            try:
                verdict['recovery'] = recover_worker_failure(output / 'export', campaign, label, original[label])
            except (Exception, KeyboardInterrupt):
                verdict['recovery'] = dict(qualifying=False, state='unavailable')
        print('FAIL: isolated campaign: ' + type(error).__name__, file=sys.stderr, flush=True)
    finally:
        try:
            with admission_update():
                resources.close()
        except (Exception, KeyboardInterrupt) as error:
            summary['passed'] = False
            close_error = record_cleanup_failure('admission-close', error)
            if summary['failure'] is None:
                summary['failure'] = close_error
        # Keep the previously published, nonpassing checkpoint until the final
        # bytes have been closed and their permissions set successfully.
        final = evidence / '.final-summary.json'
        try:
            cleanup_fields: dict[str, object] = {}
            if cleanup_failures:
                cleanup_fields['cleanup_failure'] = cleanup_failures[0]
            if len(cleanup_failures) > 1:
                cleanup_fields['additional_cleanup_failures'] = cleanup_failures[1:]
            write_json(final, admission_summary({**summary, **cleanup_fields}))
            final.replace(evidence / 'summary.json')
        except (Exception, KeyboardInterrupt) as error:
            print('FAIL: campaign summary export: ' + type(error).__name__, file=sys.stderr, flush=True)
            raise
    return 0 if summary['passed'] else 1


def main():
    global DIAGNOSTICS, FIRST_QUALIFICATION_SIGNAL
    FIRST_QUALIFICATION_SIGNAL = None
    ADMISSION_EVENTS.clear()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence-dir', type=Path)
    parser.add_argument('--watch-diagnostics', action='store_true',
                        help='retain bounded first-failure metadata in the private fixture')
    parser.add_argument('--observer-diagnostics', action='store_true',
                        help='include closed primitive exception metadata in Watch diagnostics')
    parser.add_argument('--observer-identity-diagnostics', action='store_true',
                        help='correlate private task identities and export only qualification-local aliases')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--isolated-trials', action='store_true',
                      help='run the complete matrix in independently confined PID namespaces')
    mode.add_argument('--isolated-trial', choices=[label for _, label in MATRIX], help=argparse.SUPPRESS)
    parser.add_argument('--campaign-id', help=argparse.SUPPRESS)
    parser.add_argument('--synchronized-samples', action='store_true',
                        help='require the dedicated per-leaf snapshot protocol for all isolated workers')
    args = parser.parse_args()
    if args.synchronized_samples and not (args.isolated_trials or args.isolated_trial):
        parser.error('--synchronized-samples requires isolated trials')
    if args.isolated_trial or args.campaign_id:
        if not args.isolated_trial or not re.fullmatch('[0-9a-f]{32}', args.campaign_id or '') or os.getpid() != 1:
            parser.error('isolated worker requires the campaign namespace and identifier')
    if args.observer_diagnostics and not args.watch_diagnostics:
        parser.error('--observer-diagnostics requires --watch-diagnostics')
    if args.observer_identity_diagnostics and not (args.observer_diagnostics and args.watch_diagnostics):
        parser.error('--observer-identity-diagnostics requires --observer-diagnostics and --watch-diagnostics')
    DIAGNOSTICS = None
    os.umask(0o077)
    root = Path(tempfile.mkdtemp(prefix='zenity-autonomous-', dir='/tmp'))
    evidence = args.evidence_dir.resolve() if args.evidence_dir else root
    if evidence != root:
        evidence.mkdir(mode=0o700, parents=True, exist_ok=False)
    if args.isolated_trials:
        with ExitStack() as handlers:
            for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                handlers.callback(signal.signal, number, signal.signal(number, qualification_interrupt))
            return isolated_campaign(args, ExitStack(), evidence)
    print(f'Evidence: {evidence}\nPrivate fixture: {root}', flush=True)
    observer_module = load_module('autonomous_observer', 'process-observer.py')
    events_module = load_module('autonomous_events', 'zenity-x11-events.py')
    rows, gates, active, routes = [], {}, set(), {}
    in_flight = None
    retirement_interrupts = None
    recorded_stop = None
    resources = ExitStack()
    session = None
    server = None
    server_serving = False
    passed = False
    failure = None
    errors = []
    diagnostic_label = 'unknown'

    worker_trace = None

    def trace_phase(name):
        if worker_trace is not None:
            worker_trace.phase(name)

    def record_failure(phase, error=None):
        nonlocal passed, failure, recorded_stop
        if error is not None and error is recorded_stop:
            return
        if retirement_interrupts is not None and ADMISSION_INTERRUPTS is retirement_interrupts:
            pending = retirement_interrupts.first
            if pending is not None and pending is not recorded_stop:
                if error is pending:
                    recorded_stop = pending
                elif error is None or error is not retirement_interrupts.active_error:
                    record_failure('Scenario qualification failed.', pending)
        passed = False
        if worker_trace is not None:
            worker_trace.failure(phase == 'Scenario qualification failed.', error)
        if DIAGNOSTICS is not None:
            cleanup = phase != 'Scenario qualification failed.'
            try:
                DIAGNOSTICS.capture(diagnostic_label, 'cleanup' if cleanup else 'scenario',
                                    'evidence-export' if phase == 'Qualification evidence export failed.' else
                                    'cleanup-failure' if cleanup else 'scenario-failure',
                                    error if error is not None else ValueError())
            except BaseException:
                DIAGNOSTICS.incomplete = True
        entry = {'phase': phase}
        if error is not None:
            entry['category'] = type(error).__name__
            number = getattr(error, 'errno', None)
            if type(number) is int and 0 < number < 4096:
                entry['errno'] = number
        errors.append(entry)
        if failure is None:
            failure = phase
        print('FAIL: ' + phase, file=sys.stderr, flush=True)

    def record_cleanup(path, value):
        try:
            write_json(path, value)
        except BaseException as error:
            record_failure('Cleanup evidence write failed.', error)

    def save_terminal(label, state, observed_exposures=()):
        proof = dict(state) if state is not None else {'observation_complete': False}
        if state is None and observed_exposures:
            proof['url_in_argv'] = sorted(observed_exposures)
        proof['scope_label'] = label
        try:
            proof['terminal_populated'] = application_leaf_populated(label)
            if proof['terminal_populated']:
                record_failure('Application cgroup occupied before rescue.')
        except BaseException as error:
            proof['observation_complete'] = False
            record_failure('Terminal cgroup observation failed.', error)
        record_cleanup(root / (label + '.final-before-rescue.json'), proof)
        if worker_trace is not None:
            worker_trace.terminal(proof.get('terminal_populated'), state, observed_exposures)

    def mark_rescue(label):
        trace_phase('rescue-attempt')
        record_cleanup(root / (label + '.rescue.json'), dict(label=label, monotonic_ns=time.monotonic_ns(),
                                                            event='failure-before-rescue'))

    def save_fault_measurement(label, process, watch, *, after=False):
        try:
            if after:
                packet = dict(schema=1, qualifying=False, scope_label=label, phase='after-rescue',
                              monotonic_ns=time.monotonic_ns(), child=child_observation(process))
                suffix = '.after-rescue.json'
            else:
                packet = fault_before_rescue(label, process, watch)
                suffix = '.fault-before-rescue.json'
            validate_fault_measurement(packet, label, packet['phase'])
            if worker_trace is not None:
                worker_trace.measurement(packet)
            record_cleanup(root / (label + suffix), packet)
        except BaseException as error:
            record_failure('Cleanup evidence write failed.', error)

    def stop_starting_watch():
        if watch is not None:
            try:
                watch.stop_after_failed_start()
            except BaseException as error:
                record_failure('Startup sampler cleanup failed.', error)

    def release_sampling_channel():
        nonlocal channel
        if channel is not None:
            try:
                retire_sampler(channel, label)
            except BaseException as error:
                record_failure('Sampling release failed.', error)
            else:
                channel = None

    def finalize_trial(label, process, watch):
        nonlocal diagnostic_label, in_flight
        diagnostic_label = label
        rescue_attempted = False
        fault_measured = False

        @admission_update()
        def release():
            nonlocal in_flight, retirement_interrupts, rescue_attempted
            # The campaign always has a fallback until the mandatory releases own the trial.
            retirement_interrupts = ADMISSION_INTERRUPTS
            in_flight = None
            release_sampling_channel()
            # Rescue remains possible even if a malformed snapshot or a
            # failed pidfd interrupted the per-identity rescue above.
            if process.poll() is None:
                record_failure('Direct child remained alive before rescue.')
                if not fault_measured:
                    save_fault_measurement(label, process, watch)
                try:
                    if args.synchronized_samples:
                        require(channel is None, 'Unconfirmed sampling shutdown')
                        check_leaf_frozen(label, False)
                    if not rescue_attempted:
                        mark_rescue(label)
                    rescue_attempted = True
                    kill_and_wait_child(process, 10)
                except BaseException as error:
                    record_failure('Direct child cleanup failed.', error)
                    record_cleanup(root / (label + '.parent-cleanup-error.json'),
                                   {'category': type(error).__name__})
            if rescue_attempted:
                save_fault_measurement(label, process, watch, after=True)
            try:
                watch.observer.close()
            except BaseException as error:
                record_failure('Native observer cleanup failed.', error)
            try:
                watch.result.close()
            except BaseException as error:
                record_failure('Result witness cleanup failed.', error)
                record_cleanup(root / (label + '.result-cleanup-error.json'),
                               {'category': type(error).__name__})

        try:
            state = None
            try:
                in_flight = release
                observed = watch.finish()
                validate_process_observation(observed)
                state = observed
            except BaseException as error:
                record_failure('Terminal process observation failed.', error)
                record_cleanup(root / (label + '.observer-error.json'), {'category': type(error).__name__})
            observed_exposures = getattr(watch.observer, 'leaks', ()) if state is None else ()
            if state is None and observed_exposures:
                record_failure('URL argument exposure in incomplete observation.')
            if state is not None and state['url_in_argv']:
                record_failure('Terminal URL argument exposure.')
            release_sampling_channel()
            # An older sample is only a rescue hint, never a replacement
            # for missing terminal evidence. Identity checks still precede
            # each signal below, and the private fixture is retained.
            rescue = state
            if rescue is None and watch.last is not None:
                try:
                    validate_process_observation(watch.last)
                    rescue = watch.last
                except BaseException as error:
                    record_failure('Rescue observation is incomplete.', error)
            live_residue = (state is not None and bool(state['live'])) or process.poll() is None
            if live_residue:
                record_failure('Live process residue before rescue.')
            save_terminal(label, state, observed_exposures)
            if errors:
                save_fault_measurement(label, process, watch)
                fault_measured = True
            if live_residue or (rescue is not None and rescue['live']):
                if getattr(watch, 'channel', None) is not None:
                    require(channel is None, 'Unconfirmed sampling shutdown')
                    check_leaf_frozen(label, False)
                rescue_attempted = True
                mark_rescue(label)
                if process.poll() is None:
                    process.terminate()
                for pid, identity in (rescue['live'].items() if rescue is not None else ()):
                    handle = None
                    try:
                        handle = os.pidfd_open(int(pid))
                        current = observer_module.process_row(Path(f'/proc/{pid}/stat'))
                        if current and current['start'] == identity['start']:
                            signal.pidfd_send_signal(handle, signal.SIGKILL)
                    except (ProcessLookupError, FileNotFoundError):
                        pass
                    except BaseException as error:
                        record_failure('Process identity cleanup failed.', error)
                        record_cleanup(root / (label + '.identity-cleanup-error.json'),
                                       {'category': type(error).__name__})
                    finally:
                        if handle is not None:
                            os.close(handle)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    # Popen still owns this unreaped direct child; it is
                    # safe to rescue even if no observer sample succeeded.
                    kill_and_wait_child(process, 10)
        except BaseException as error:
            record_failure('Process cleanup failed.', error)
            record_cleanup(root / (label + '.cleanup-error.json'), {'category': type(error).__name__})
        finally:
            release()

    old_handlers = {number: signal.signal(number, qualification_interrupt)
                    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}

    try:
        matrix = [(name, label) for name, label in MATRIX if args.isolated_trial in (None, label)]
        channels = {}
        admissions = trial_admissions([label for _, label in matrix], resources,
                                      **({'channels': channels} if args.synchronized_samples else {}))
        if args.isolated_trial:
            write_json(root / 'trial-identity.json', dict(label=args.isolated_trial, campaign=args.campaign_id,
                       leaf=leaf_identity(args.isolated_trial), pid_namespace=Path('/proc/self/ns/pid').stat().st_ino))
            worker_trace = WorkerFailureTrace(evidence, args.campaign_id, args.isolated_trial)
        if args.watch_diagnostics:
            DIAGNOSTICS = FailureDiagnostics(root)
            DIAGNOSTICS.register_observer(observer_module, include_result_stat=args.observer_diagnostics)
            if args.observer_identity_diagnostics:
                DIAGNOSTICS.register_identity_observer(observer_module)
        os_release = dict(line.split('=', 1) for line in Path('/etc/os-release').read_text().splitlines()
                          if '=' in line)
        distro = tuple(os_release.get(key, '').strip('"') for key in ('ID', 'VERSION_ID'))
        require(distro == ('fedora', '45') and os.uname().machine == 'x86_64' and
                subprocess.run(['rpm', '--eval', '%{_arch}'], capture_output=True,
                               text=True, check=True).stdout.strip() == 'x86_64',
                'Real Zenity qualification requires Fedora 45 x86_64 Workstation')
        identity = source_identity()
        observer_module.observer_binary()
        write_json(root / 'source-identity.json', identity)
        for name in ('home', 'config', 'state', 'data', 'cache', 'runtime', 'bin',
                     'private-diagnostics', 'output 100% $ é'):
            (root / name).mkdir(mode=0o700)
        output = root / 'output 100% $ é'
        shared = dict(os.environ, HOME=str(root / 'home'), XDG_CONFIG_HOME=str(root / 'config'),
                      XDG_STATE_HOME=str(root / 'state'), XDG_DATA_HOME=str(root / 'data'),
                      XDG_CACHE_HOME=str(root / 'cache'), XDG_RUNTIME_DIR=str(root / 'runtime'),
                      PYTHONNOUSERSITE='1', LC_ALL='C.UTF-8', GSK_RENDERER='cairo', FIXTURE_AUTONOMOUS='1',
                      FIXTURE_OUTPUT=str(output), FIXTURE_DIALOG_LOG_DIR=str(root))
        for key in tuple(shared):
            if key.startswith('YTDLP_') or key in ('PYTHONPATH', 'PYTHONHOME', 'BASH_ENV', 'ENV',
                                                  'GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN',
                                                  'GITHUB_ENTERPRISE_TOKEN'):
                shared.pop(key)
        shared.update(YTDLP_ARIA2_MANAGED_RUNTIME_UPDATE='0', YTDLP_DISABLE_REMOTE_EJS='1')
        ffmpeg = shutil.which('ffmpeg')
        require(ffmpeg and shutil.which('aria2c') and shutil.which('ffprobe'), 'Real media tools are required')
        prepare_runtime(root, shared)
        session = events_module.Session(root)
        shared.update(session.env)
        versions = json.loads((root / 'tools.json').read_text())
        for name, flag in (('zenity', '--version'), ('aria2c', '--version'), ('ffmpeg', '-version'),
                           ('ffprobe', '-version'), ('nautilus', '--version')):
            executable = shutil.which(name)
            require(executable is not None, 'A required graphical/media tool is absent')
            completed = subprocess.run([executable, flag], env=shared, capture_output=True,
                                       text=True, check=True, timeout=10)
            versions[name] = completed.stdout.splitlines()[0]
        write_json(root / 'tools.json', versions)
        event_path = PROJECT / 'tests/zenity-x11-events.py'
        zenity = root / 'bin/zenity'
        zenity.write_text('#!/usr/bin/python3\nimport os, sys\n' +
                          f'os.execv(sys.executable, [sys.executable, "-I", "-B", {str(event_path)!r}, *sys.argv[1:]])\n')
        zenity.chmod(0o700)
        opener = root / 'bin/xdg-open'
        opener.write_text('#!/usr/bin/python3\nimport os, sys\n' +
                          f'os.execv(sys.executable, [sys.executable, "-I", "-B", {str(event_path)!r}, '
                          '"--autonomous-open-folder", *sys.argv[1:]])\n')
        opener.chmod(0o700)
        slow = root / 'bin/ffmpeg'
        slow.write_text('''#!/usr/bin/python3
import os, sys
from pathlib import Path
args = sys.argv[1:]
if os.environ.get('FIXTURE_SLOW_REMUX') and '-i' in args and any(a.endswith('.mkv') for a in args):
    Path(os.environ['FIXTURE_SLOW_REMUX']).write_text(str(os.getpid()))
    args.insert(args.index('-i'), '-re')
os.execv(os.environ['FIXTURE_REAL_FFMPEG'], [os.environ['FIXTURE_REAL_FFMPEG'], *args])
''')
        slow.chmod(0o700)
        shared.update(PATH=str(root / 'bin') + os.pathsep + os.environ['PATH'], FIXTURE_REAL_FFMPEG=ffmpeg)
        source = root / 'source.mp4'
        subprocess.run([ffmpeg, '-v', 'error', '-nostdin', '-f', 'lavfi', '-i',
                        f'color=c=blue:s={FIXTURE_FRAME_WIDTH}x{FIXTURE_FRAME_HEIGHT}:r=10,noise=alls=20:allf=t+u:all_seed=7',
                        '-f', 'lavfi', '-i', 'sine=frequency=880', '-t', '4', '-c:v', 'libx264',
                        '-preset', 'ultrafast', '-crf', '0', '-c:a', 'aac', '-movflags', '+faststart',
                        str(source)], check=True, timeout=20, env=shared)
        expected_hash = decoded_hash(source, ffmpeg)
        write_json(root / 'environment.json', dict(python=sys.version, kernel=os.uname().release,
                   os_release=Path('/etc/os-release').read_text(), display_isolated=True, renderer='cairo'))
        handler = make_media_handler(routes, active, root / 'dialog-events.jsonl')
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
        server.daemon_threads = True
        # A refused start leaves a bound socket without a serve_forever loop to stop.
        with admission_update():
            threading.Thread(target=server.serve_forever, daemon=True).start()
            server_serving = True
        base = f'http://127.0.0.1:{server.server_port}'
        for scenario, label in matrix:
            diagnostic_label = label
            print(f'Running {label}', flush=True)
            gates[label] = threading.Event()
            routes['/' + label + '.mp4'] = (label, source, gates[label],
                                           root / (label + '.barrier-failed.json'), scenario == 'error')
            seed = root / (label + '.seed.json')
            write_json(seed, dict(id=label, title=label, extractor='generic', extractor_key='Generic',
                                 webpage_url=base + '/request/' + label, duration=4,
                                 formats=[dict(format_id='av', url=base + '/' + label + '.mp4',
                                               ext='mp4', protocol='http', vcodec='h264', acodec='aac')]))
            token = os.urandom(24).hex()
            race_side = ('before-publication' if int(label.rsplit('-', 1)[1]) < 5 else 'after-publication') \
                if scenario == 'cancel-success-race' else None
            final = output / f'{label} [{label}].mkv'
            env = dict(shared, FIXTURE_LABEL=label, FIXTURE_SCENARIO=scenario, FIXTURE_SEED=str(seed),
                       FIXTURE_URL=base + '/request/' + label, YTDLP_QUALIFICATION_TOKEN=token,
                       FIXTURE_EXPECTED_FINAL=str(final))
            if race_side:
                env['FIXTURE_RACE_SIDE'] = race_side
            if scenario in ('cancel-ffmpeg', 'cancel-success-race'):
                env['FIXTURE_SLOW_REMUX'] = str(root / (label + '.remux'))
            raw = root / 'private-diagnostics' / (label + '.raw')
            require(not application_leaf_populated(label), 'Application cgroup occupied before launch')
            channel = resources.enter_context(channels.pop(label)) if args.synchronized_samples else None
            with ExitStack() as starting:
                observer = (observer_module.Observer(token, diagnostics=True, identity_diagnostics=True)
                            if args.observer_identity_diagnostics else
                            observer_module.Observer(token, diagnostics=True) if args.observer_diagnostics else
                            observer_module.Observer(token))
                starting.callback(observer.close)
                observer.use_leaf(label)
                process = None
                watch = None
                try:
                    with gui_start_scope('startup log') as logs:
                        log = logs.enter_context(raw.open('wb'))
                        with gui_start_scope('startup admission') as admissions_to_close:
                            admission = admissions_to_close.enter_context(admissions.pop(label))
                            process = launch_gui(env, log, admission)
                    observer.child(process)
                    result = ResultWitness(final, observer_module)
                    starting.callback(result.close)
                    starting.callback(stop_starting_watch)
                    # Transfer the live watcher and Startup's callbacks before a pending stop can unwind them.
                    with admission_update():
                        watch = Watch(observer, root / (label + '.topology.jsonl'), result,
                                      **({'channel': channel} if channel is not None else {}))
                        next_owner = partial(finalize_trial, label, process, watch)
                        starting.pop_all()
                        in_flight = next_owner
                except BaseException as first:
                    if process is None or in_flight is not None:
                        raise
                    record_failure('Scenario qualification failed.', first)
                    save_terminal(label, None)
                    save_fault_measurement(label, process, None)
                    release_sampling_channel()
                    if process.poll() is None:
                        record_failure('Direct child remained alive before rescue.')
                        attempted = False
                        try:
                            if args.synchronized_samples:
                                require(channel is None, 'Unconfirmed sampling shutdown')
                                check_leaf_frozen(label, False)
                            mark_rescue(label)
                            attempted = True
                            kill_and_wait_child(process, 5)
                        except BaseException as secondary:
                            record_failure('Direct child cleanup failed.', secondary)
                        finally:
                            if attempted:
                                save_fault_measurement(label, process, None, after=True)
                    else:
                        process.wait(timeout=5)
                    raise
            stage = dict(transfer_active=False, ffmpeg_active=False)
            closure = None
            cancel_child = None
            dialog_file = root / 'dialog-events.jsonl'

            def observed(complete=False):
                return read_events(dialog_file, label, complete)

            def still_running():
                require(process.poll() is None, 'GUI exited before the requested stage')
                return True

            if scenario == 'signal-entry':
                session.wait_window(label, 'entry')
                wait_until(lambda: any(event.get('event') == 'window-mapped' and event.get('dialog') == 'entry'
                                       for event in observed()), 'Entry pixels were not captured', watch, timeout=10)
                with driver_action(watch):
                    closure = time.monotonic_ns()
                    process.send_signal(signal.SIGTERM)
            elif scenario != 'error':
                # Synchronized observation also pauses startup. Charge window
                # readiness to its own budget. Preserve passive timing.
                window = session.wait_window(label, 'progress') if args.synchronized_samples else None
                wait_until(lambda: still_running() and label in active, 'Transfer barrier not reached', watch)
                if not args.synchronized_samples:
                    window = session.wait_window(label, 'progress')

                def verify_transfer():
                    require(still_running() and label in active and type(window) is int and window > 0 and
                            [w['window'] for w in session.mapped_windows()
                             if w['title'] == f'qualification:{label}:progress'] == [window],
                            'Transfer lost its active window')

                verify_transfer()
                stage['transfer_active'] = True
                if scenario in ('signal-progress', 'cancel-transfer'):
                    wait_until(lambda: len({event['value'] for event in observed()
                                            if event.get('event') == 'progress-value'}) >= 2,
                               'Mapped progress did not update during transfer', watch, timeout=10)
                    wait_until(lambda: any(event.get('event') == 'progress-rendered' and
                                           5 <= event.get('value', 0) < 99 for event in observed()),
                               'Transfer progress pixels were not captured', watch, timeout=10)
                    with driver_action(watch):
                        verify_transfer()
                        closure = time.monotonic_ns()
                        if scenario == 'signal-progress':
                            process.send_signal(signal.SIGTERM)
                        else:
                            session.progress_action(label, 'cancel', expected_window=window)
                else:
                    with driver_action(watch):
                        verify_transfer()
                        gates[label].set()
                if scenario == 'cancel-ffmpeg':
                    marker = root / (label + '.remux')
                    wait_until(marker.exists, 'Real remux was not reached', watch)
                    pid = int(marker.read_text())
                    wait_until(lambda: Path(f'/proc/{pid}/comm').read_text().strip() == 'ffmpeg',
                               'FFmpeg did not exec', watch)
                    require(str(pid) in watch.sample()['live'], 'Real FFmpeg is not an attributed live consumer')
                    stage['ffmpeg_active'] = True
                    with driver_action(watch):
                        closure = time.monotonic_ns()
                        session.progress_action(label, 'cancel', expected_window=window)
                    # child() authenticated this Popen before the live FFmpeg and the completed X11 gesture.
                    cancel_child = process
                if scenario == 'cancel-success-race':
                    threshold = 97 if race_side == 'before-publication' else 100
                    wait_until(lambda: any(event.get('event') == 'progress-value' and event['value'] >= threshold
                                            for event in observed()), 'Near-completion progress not reached', watch)
                    ffmpeg_active = False
                    if race_side == 'before-publication':
                        pid = int((root / (label + '.remux')).read_text())
                        ffmpeg_active = (str(pid) in watch.sample()['live'] and
                                         Path(f'/proc/{pid}/comm').read_text().strip() == 'ffmpeg')
                        result = watch.result_state()
                        require(ffmpeg_active and result['result_discovered'] and not result['result_published'],
                                'Pre-publication race missed live unconfirmed remux')
                    else:
                        wait_until(lambda: any(event.get('event') == 'race-publication-barrier' for event in observed()),
                                   'Published media did not reach its dialog barrier', watch, timeout=10)
                        require(final.is_file() and decoded_hash(final, ffmpeg) == expected_hash,
                                'Post-publication race lacks verified media')
                        require(watch.result_state()['result_published'],
                                'Post-publication race lacks the GUI result record')
                    mapped = any(window['title'] == f'qualification:{label}:progress'
                                 for window in session.mapped_windows())
                    require(mapped, 'Publication race lost its actual progress window')
                    closure = time.monotonic_ns()
                    with dialog_file.open('a') as stream:
                        stream.write(json.dumps(dict(event='race-attempt', monotonic_ns=closure,
                                                     label=label, mapped=mapped,
                                                     action_after_complete=False, final_present=final.is_file(),
                                                     final_verified=race_side == 'after-publication',
                                                     result_published=watch.result_state()['result_published'],
                                                     ffmpeg_active=ffmpeg_active)) + '\n')
                    with driver_action(watch):
                        session.progress_action(label, 'cancel', expected_window=window)
            try:
                wait_until(lambda: process.poll() is not None, 'GUI did not terminate', watch,
                           timeout=10 if closure is not None else 30)
            except ValueError as first:
                wait_after_progress_cancel(process, cancel_child, watch, first, label, closure, observed)
                raise
            exited = time.monotonic_ns()
            present = final.is_file()
            verified = False
            if present:
                try:
                    verified = decoded_hash(final, ffmpeg) == expected_hash
                except subprocess.CalledProcessError:
                    # Native local remuxing intentionally preserves partial
                    # media on cancellation; it has no published GUI result.
                    pass
            # The viewer is intentionally external; its own bounded driver must
            # prove both the selected location and normal closure before PASS.
            if scenario == 'open-folder':
                wait_until(lambda: any(event.get('event') == 'folder-mapped' for event in observed()),
                           'Selected folder viewer did not map', watch, timeout=10)
                require(any(window['title'] == output.name for window in session.mapped_windows()),
                        'Selected folder did not survive GUI cleanup')
                viewer_state = watch.sample()
                require(bool(viewer_state['live']), 'Selected folder viewer is no longer alive')
                with dialog_file.open('a') as stream:
                    stream.write(json.dumps(dict(event='folder-gui-exited', monotonic_ns=time.monotonic_ns(),
                                                 label=label, viewer_alive=True)) + '\n')
                with driver_action(watch):
                    (root / (label + '.viewer-release')).touch(mode=0o600)
                wait_until(lambda: any(event.get('event') == 'folder-closed' for event in observed()),
                           'Selected folder viewer did not close', watch, timeout=10)
                wait_until(lambda: not watch.sample()['live'], 'Selected folder descendants did not stop',
                           watch, timeout=10)
            state = watch.finish()
            validate_process_observation(state)
            diagnostics_clean, state_clean = privacy_evidence(root, raw)
            populated = application_leaf_populated(label)
            row = dict(process_scope='native-application-cgroup', terminal_populated=populated,
                       scenario=scenario, label=label, status=process.returncode, events=observed(complete=True),
                       output_present=present, output_verified=verified, observer_error=watch.error is not None,
                       final_live=state['live'], final_windows=session.mapped_windows(),
                       url_in_argv=state['url_in_argv'], stage=stage, closure_ns=closure, exit_ns=exited,
                       race_side=race_side, diagnostics_clean=diagnostics_clean, state_clean=state_clean)
            row.update(result_discovered=state['result_discovered'], result_published=state['result_published'],
                       partial_retained=present and not state['result_published'])
            write_json(root / (label + '.before-rescue.json'), row)
            rows.append(row)
            validate_scenario(row)
            for event in row['events']:
                if 'screenshot' in event:
                    image = root / event['screenshot']
                    require(image.is_file() and not image.is_symlink() and
                            hashlib.sha256(image.read_bytes()).hexdigest() == event['screenshot_sha256'],
                            'Captured pixel evidence changed or is absent')
            require(not (root / (label + '.barrier-failed.json')).exists(), 'Transfer barrier expired')
            gates[label].set()
            finalize_trial(label, process, watch)
            if errors:
                break
        if errors:
            raise ValueError('Individual trial finalization failed')
        if args.isolated_trial:
            require(len(rows) == 1 and rows[0]['label'] == args.isolated_trial, 'Isolated trial is incomplete')
            validate_scenario(rows[0])
        else:
            validate_evidence(dict(schema=1, scenarios=rows))
        for row in rows:
            label = row['label']
            saved = json.loads((root / (label + '.final-before-rescue.json')).read_bytes())
            validate_process_observation(saved)
            require(saved['scope_label'] == label and saved['terminal_populated'] is False and
                    saved['live'] == {} and not saved['url_in_argv'] and
                    type(saved['argv_exit_gaps']) is int and saved['argv_exit_gaps'] >= 0 and
                    all(saved[key] is row[key] for key in ('result_published', 'result_discovered')),
                    'Invalid saved terminal evidence')
        require(source_identity() == identity, 'Candidate source changed during qualification')
        passed = True
    except BaseException as error:
        record_failure('Scenario qualification failed.', error)
    finally:
        # Preserve the application verdict before rescue. Cleanup may turn PASS
        # into FAIL, but can never erase an earlier observation failure.
        for number in old_handlers:
            try:
                signal.signal(number, signal.SIG_IGN)
            except BaseException as error:
                record_failure('Cleanup signal handler setup failed.', error)
        record_cleanup(root / 'summary.json', admission_summary(dict(schema=1, passed=False, failure=failure,
                                                                    errors=errors, scenarios=rows)))
        if in_flight is not None:
            trace_phase('finish-observer')
            in_flight()
        trace_phase('close-admissions')
        try:
            resources.close()
        except OSError as error:
            record_failure('Cgroup admission cleanup failed.', error)
        trace_phase('close-utilities')
        try:
            observer_module.close_utilities()
        except BaseException as error:
            record_failure('Native identity helper cleanup failed.', error)
        trace_phase('release-gates')
        for gate in gates.values():
            try:
                gate.set()
            except BaseException as error:
                record_failure('Fixture barrier cleanup failed.', error)
        trace_phase('close-server')
        try:
            if server is not None:
                if server_serving:
                    try:
                        server.shutdown()
                    except BaseException as first:
                        try:
                            server.server_close()
                        except BaseException:
                            first.add_note('Fixture server socket close also failed.')
                        raise
                server.server_close()
        except BaseException as error:
            record_failure('Fixture server cleanup failed.', error)
            record_cleanup(root / 'server-cleanup-error.json', {'category': type(error).__name__})
        finally:
            trace_phase('close-session')
            if session:
                try:
                    session.close()
                except BaseException as error:
                    record_failure('Fixture session cleanup failed.', error)
                    record_cleanup(root / 'session-cleanup-error.json', {'category': type(error).__name__})
        for raw in (root / 'private-diagnostics').glob('*.raw'):
            try:
                raw.unlink()
            except BaseException as error:
                record_failure('Private diagnostic cleanup failed.', error)
                record_cleanup(root / 'diagnostic-cleanup-error.json', {'category': type(error).__name__})
        for number, handler in old_handlers.items():
            try:
                signal.signal(number, handler)
            except BaseException as error:
                record_failure('Qualification signal handler restoration failed.', error)
        if DIAGNOSTICS is not None:
            if DIAGNOSTICS.incomplete:
                record_failure('First-failure diagnostic is incomplete.')
            elif DIAGNOSTICS.events and passed:
                # Metadata is not a success oracle; an error observed only by
                # the opt-in diagnostic still prevents a diagnostic-run PASS.
                record_failure('First-failure diagnostic recorded an error.')
            try:
                write_json(root / 'watch-first-failure-summary.json', DIAGNOSTICS.snapshot())
            except BaseException as error:
                DIAGNOSTICS.incomplete = True
                record_failure('First-failure diagnostic snapshot failed.', error)
        record_cleanup(root / 'summary.json', admission_summary(dict(schema=1, passed=False, failure=failure,
                                                                    errors=errors, scenarios=rows)))
        trace_phase('export')
        try:
            summary = dict(schema=1, scope='trial' if args.isolated_trial else 'campaign', passed=passed,
                           failure=failure, errors=errors, scenarios=rows)
            export_evidence(root, evidence, admission_summary(summary))
        except BaseException as error:
            record_failure('Qualification evidence export failed.', error)
            if DIAGNOSTICS is not None:
                try:
                    write_json(root / 'watch-first-failure-summary.json', DIAGNOSTICS.snapshot())
                except BaseException as snapshot_error:
                    DIAGNOSTICS.incomplete = True
                    record_failure('First-failure diagnostic snapshot failed.', snapshot_error)
    if passed:
        for row in rows:
            print(f"PASS: {row['label']}", flush=True)
    if not args.isolated_trial:
        print('PASS: autonomous Zenity qualification' if passed else 'FAIL: autonomous Zenity qualification', flush=True)
    return 0 if passed else 1


if __name__ == '__main__':
    sys.exit(main())
