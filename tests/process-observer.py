# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui tests/process-observer.py: private Rust observer client."""

import argparse
import atexit
from contextlib import contextmanager
import errno
import importlib.util
import json
import os
from functools import cache
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time


_SNAPSHOT_GROUP = frozenset(('snapshot_group_missing', 'snapshot_group_syntax', 'snapshot_group_range',
                             'snapshot_group_negative', 'snapshot_group_sentinel'))
_REGISTERED_GROUP = frozenset(('registered_group_missing', 'registered_group_syntax', 'registered_group_range',
                               'registered_group_negative', 'registered_group_sentinel'))
_CLASSIFIED_GROUP = _SNAPSHOT_GROUP | _REGISTERED_GROUP
_QUIESCENT_GROUP = frozenset(f'quiescent_{stage}_{reason}'
                             for stage in ('initial', 'before_pidfd', 'after_pidfd')
                             for reason in ('missing', 'syntax', 'range', 'negative', 'sentinel'))
_OPERATIONS = _CLASSIFIED_GROUP | frozenset(('stat', 'status', 'group_open', 'thread_open', 'pidfd_open', 'fdinfo',
                         'poll', 'inventory', 'environ_open', 'environ_read', 'cmdline_open',
                         'cmdline_read', 'close', 'identity', 'protocol', 'clock', 'limit',
                         'generation_stat_open', 'generation_stat_read', 'result_argv', 'stat_pid', 'stat_state',
                         'stat_parent', 'stat_group', 'stat_session',
                         'stat_flags', 'stat_threads', 'stat_start', 'stat_parse', 'inventory_incomplete', 'members_open', 'members_read',
                         'members_utf8', 'members_integer', 'members_zero'))
_PHASES = frozenset(('discovery', 'attribution', 'sample', 'query', 'protocol'))
_SOURCES = frozenset(('unknown', 'marker', 'known_identity', 'descendant', 'registered'))
_COORDINATES = ('pid', 'tid', 'start', 'task_start')
_DETAILS = {'schema', 'complete', 'errno', 'operation', 'phase', 'source'}


def _number(value, lower=0):
    return type(value) is int and lower <= value <= (1 << 64) - 1


def _valid_row(row):
    return (isinstance(row, dict) and set(row) == {'state', 'start', 'parent', 'group', 'session'}
            and row['state'] in tuple('RSDTtWXxKPIwZ') and _number(row['start'])
            and all(_number(row[k]) and row[k] <= 0xffffffff for k in ('parent', 'group', 'session')))


def copy_diagnostic(packet):
    if (not isinstance(packet, dict) or set(packet) != _DETAILS
            or type(packet['schema']) is not int or packet['schema'] != 3
            or type(packet['complete']) is not bool or not _number(packet['errno'], 1)
            or packet['errno'] > 4095 or packet['operation'] not in _OPERATIONS
            or packet['phase'] not in _PHASES or packet['source'] not in _SOURCES):
        raise ValueError('Invalid native observation diagnostic')
    if packet['operation'] in _SNAPSHOT_GROUP and (packet['complete'], packet['errno'], packet['phase'], packet['source']) != (
            True, errno.EIO, 'query', 'unknown'):
        raise ValueError('Invalid snapshot group diagnostic')
    if packet['operation'] in _REGISTERED_GROUP and (packet['complete'], packet['errno'], packet['phase'], packet['source']) != (
            True, errno.EIO, 'attribution', 'registered'):
        raise ValueError('Invalid registered group diagnostic')
    return dict(packet)


def _is_sample_command(command):
    if command == 'SAMPLE':
        return True
    fields = command.split(' ')
    if len(fields) not in (2, 3) or fields[0] != 'SAMPLE_RESULT':
        return False
    for field, suffix in zip(fields[1:], (b'/download-video.sh', b'/result.txt')):
        if not 0 < len(field) <= 8192 or len(field) % 2 or re.fullmatch(r'[0-9a-fA-F]+', field) is None:
            return False
        path = bytes.fromhex(field)
        if not path.startswith(b'/') or not path.endswith(suffix) or 0 in path:
            return False
    return True


def copy_cmdline_read(packet):
    """Closed metadata for the failing read on the already authenticated task."""
    fields = {'attempt', 'prefix_bytes', 'task', 'pidfd'}
    sampled = {'sampled_state', 'sampled_exiting'}
    if (not isinstance(packet, dict) or set(packet) not in (fields, fields | sampled)
            or not _number(packet['attempt'], 1) or packet['attempt'] > (1 << 32) - 1
            or not _number(packet['prefix_bytes']) or packet['prefix_bytes'] > 8 * 1024 * 1024
            or packet['prefix_bytes'] > (packet['attempt'] - 1) * 4096
            or packet['task'] not in ('leader', 'thread')
            or packet['pidfd'] not in ('running', 'exited', 'hung_up', 'unavailable')
            or ('sampled_state' in packet and (
                packet['sampled_state'] not in tuple('RSDTtWXxKPIwZ')
                or type(packet['sampled_exiting']) is not bool))):
        raise ValueError('Invalid native command-line read diagnostic')
    return dict(packet)


def copy_membership_read(packet, primary):
    """Project the first failing leaf read and the checked release of an already bound group."""
    fields = {'stage', 'operation', 'errno', 'read_close_failed', 'release_errno', 'both_releases_failed'}
    if not isinstance(packet, dict) or set(packet) != fields:
        raise ValueError('Invalid native membership diagnostic fields')
    step, op, number, release = (packet[key] for key in ('stage', 'operation', 'errno', 'release_errno'))
    if (step not in ('enumerate', 'confirm-bound', 'confirm-missing')
            or op not in ('members_open', 'members_read', 'members_utf8', 'members_integer', 'members_zero', 'close')
            or not _number(number, 1) or number > 4095
            or (op in ('members_utf8', 'members_integer', 'members_zero') and number != errno.EIO)
            or type(packet['read_close_failed']) is not bool or type(packet['both_releases_failed']) is not bool
            or (op == 'close' and not packet['read_close_failed'])
            or (op == 'members_open' and packet['read_close_failed'])
            or (release is not None and (step != 'confirm-bound' or not _number(release, 1) or release > 4095))
            or (packet['both_releases_failed'] and release is None)):
        raise ValueError('Invalid native membership diagnostic')
    scope = ('query', 'unknown') if step == 'enumerate' else ('attribution', 'registered')
    if (primary['complete'] is not True or (primary['phase'], primary['source']) != scope
            or (step == 'confirm-missing' and (primary['errno'] not in (errno.ENOENT, errno.ESRCH)
                or primary['operation'] not in ('group_open', 'stat', 'pidfd_open', 'fdinfo', 'poll')))
            or (step != 'confirm-missing' and (primary['operation'], primary['errno']) != (op, number))):
        raise ValueError('Membership diagnostic does not match the primary observation fault')
    return dict(packet)


def copy_registered_group_read(rank, primary):
    """Validate the read ordinal against the already checked primary diagnostic."""
    if type(rank) is not int or rank not in (1, 2, 3) or primary['operation'] not in _REGISTERED_GROUP:
        raise ValueError('Invalid registered group read')
    return rank


def copy_identity_diagnostic(packet, *, command=None):
    if set(packet) != _DETAILS.union(_COORDINATES) or not all(_number(packet[k]) for k in _COORDINATES):
        raise ValueError('Invalid private observation coordinates')
    if packet['operation'] in _QUIESCENT_GROUP:
        pid, start = packet['pid'], packet['start']
        if (not 0 < pid <= 0x7fffffff or not start or packet['tid'] != pid or packet['task_start'] != start
                or command != f'QUIESCENT {pid} {start}' or packet['complete'] is not True
                or (packet['errno'], packet['phase'], packet['source']) != (errno.EIO, 'query', 'unknown')):
            raise ValueError('Invalid quiescence group diagnostic')
        # Check the common schema without admitting query-only names in unrelated reports.
        copy_diagnostic({k: packet[k] for k in _DETAILS} | {'operation': 'stat_group'})
        return dict(packet)
    if packet['operation'] in _CLASSIFIED_GROUP and not (
            0 < packet['pid'] <= 0xffffffff and packet['pid'] == packet['tid'] and packet['start'] == packet['task_start'] == 0):
        scope = 'snapshot' if packet['operation'] in _SNAPSHOT_GROUP else 'registered'
        raise ValueError(f'Invalid {scope} group coordinates')
    return dict(copy_diagnostic({k: packet[k] for k in _DETAILS}), **{k: packet[k] for k in _COORDINATES})


def copy_identity_export(packet):
    if set(packet) != _DETAILS.union(('group', 'task')):
        raise ValueError('Invalid public observation coordinates')
    result = copy_diagnostic({k: packet[k] for k in _DETAILS})
    if result['operation'] in _CLASSIFIED_GROUP and (packet['group'] is not None or packet['task'] is not None):
        scope = 'snapshot' if result['operation'] in _SNAPSHOT_GROUP else 'registered'
        raise ValueError(f'Invalid public {scope} group alias')
    for name, prefix in (('group', 'g'), ('task', 't')):
        alias = packet[name]
        if alias is not None and not (isinstance(alias, str) and re.fullmatch(prefix + '[1-9][0-9]{0,3}', alias)):
            raise ValueError('Invalid public observation alias')
        result[name] = alias
    return result


class IdentityProjection:
    """Allocate bounded local labels. A numeric TID alone cannot identify a thread."""
    def __init__(self):
        self.groups = {}
        self.threads = {}

    @staticmethod
    def _alias(aliases, prefix, key):
        if key not in aliases:
            if len(aliases) >= 1024:
                raise ValueError('Too many diagnostic aliases')
            aliases[key] = prefix + str(len(aliases) + 1)
        return aliases[key]

    def project(self, packet):
        packet = copy_identity_diagnostic(packet)
        group, task = None, None
        if packet['pid'] and packet['start']:
            key = (packet['pid'], packet['start'])
            group = self._alias(self.groups, 'g', key)
            if packet['tid'] and packet['task_start']:
                task = self._alias(self.threads, 't', (*key, packet['tid'], packet['task_start']))
        return dict({k: packet[k] for k in _DETAILS}, group=group, task=task)


class ObservationError(OSError):
    """One native refusal; its text contains no fixture data."""
    def __init__(self, number, detail=None, *, origin=None):
        super().__init__(number, 'Incomplete process observation')
        self.detail = detail
        self.origin = origin
        self.result_stat_stage = None
        self.cmdline_read = None
        self.membership_read = None
        self.membership_incomplete = False
        self.registered_group_read = None
        self.registered_group_read_incomplete = False
        self.descendant_repoll_errno = None
        self.descendant_repoll_incomplete = False


def _identities(items):
    """Validate native PID/start pairs before Python integer equality or hashing."""
    if not isinstance(items, list):
        raise ObservationError(errno.EIO, origin='protocol')
    result = set()
    for item in items:
        if (not isinstance(item, list) or len(item) != 2 or not _number(item[0], 1) or
                item[0] > 0x7fffffff or not _number(item[1]) or tuple(item) in result):
            raise ObservationError(errno.EIO, origin='protocol')
        result.add(tuple(item))
    return result


def _validate_sample(state, known, external, *, result_query):
    fields = {'monotonic_ns', 'live', 'zombies', 'url_in_argv', 'known', 'external'}
    if result_query:
        fields.add('result_candidates')
    if (not fields <= state.keys() <= fields | {'argv_exit_gaps'} or not _number(state['monotonic_ns']) or
            ('argv_exit_gaps' in state and not _number(state['argv_exit_gaps'])) or
            not isinstance(state['live'], dict) or not isinstance(state['zombies'], list)):
        raise ObservationError(errno.EIO, origin='protocol')
    for key, row in state['live'].items():
        if (not isinstance(key, str) or not re.fullmatch(r'[1-9][0-9]{0,9}', key) or
                not _valid_row(row) or (int(key), row['start']) not in known or (int(key), row['start']) in external):
            raise ObservationError(errno.EIO, origin='protocol')
    zombies = state['zombies']
    if (any(not _number(pid, 1) or pid > 0x7fffffff or str(pid) in state['live'] for pid in zombies)
            or len(zombies) != len(set(zombies))):
        raise ObservationError(errno.EIO, origin='protocol')


def _validate_result_candidates(state, has_operand):
    candidates, live = state['result_candidates'], state['live']
    if not isinstance(candidates, list):
        raise ObservationError(errno.EIO, origin='protocol')
    pids = set()
    for item in candidates:
        if (not isinstance(item, list) or len(item) != 3 or not _number(item[0], 1) or
                not _number(item[1]) or type(item[2]) is not bool or (item[2] and not has_operand)):
            raise ObservationError(errno.EIO, origin='protocol')
        pid, start, _ = item
        row = live.get(str(pid))
        if (pid in pids or row is None or row['state'] in ('Z', 'X', 'x') or
                (row['start'], row['group'], row['session']) != (start, pid, pid)):
            raise ObservationError(errno.EIO, origin='protocol')
        pids.add(pid)


def copy_stat_failure(packet):
    """Validate the public part of a result-file STAT failure without process coordinates."""
    fields = {'stage', 'origin', 'errno'}
    if (not isinstance(packet, dict) or packet.get('stage') not in ('before-argv', 'after-argv')
            or packet.get('origin') not in ('native', 'protocol', 'transport')
            or not _number(packet.get('errno'), 1) or packet['errno'] > 4095):
        raise ValueError('Invalid result STAT diagnostic')
    if packet['origin'] == 'native':
        if set(packet) != fields.union(('native',)):
            raise ValueError('Invalid native result STAT diagnostic')
        native = copy_diagnostic(packet['native'])
        if not native['complete'] or native['errno'] != packet['errno']:
            raise ValueError('Inconsistent native result STAT diagnostic')
        return dict(packet, native=native)
    if set(packet) != fields:
        raise ValueError('Invalid result STAT diagnostic fields')
    return dict(packet)


def result_stat_failure(error):
    if not isinstance(error, ObservationError) or error.result_stat_stage is None or error.origin is None:
        return None
    packet = dict(stage=error.result_stat_stage, origin=error.origin, errno=error.errno)
    if error.origin == 'native':
        detail = copy_identity_diagnostic(error.detail)
        packet['native'] = {key: detail[key] for key in _DETAILS}
    return copy_stat_failure(packet)


@cache
def observer_binary():
    spec = importlib.util.spec_from_file_location('qualification_observer_build',
                                                  Path(__file__).resolve().with_name('observer_build.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.observer_binary()


class _Connection:
    """One persistent child, private pipes, serialized requests and deterministic shutdown."""
    def __init__(self):
        self.process = subprocess.Popen([str(observer_binary())], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, env={'LC_ALL': 'C'}, close_fds=True)
        self.lock = threading.Lock()

    @staticmethod
    def _reply(raw, *, stat=False, generation=False, snapshot=False, sample_command=''):
        def unique_fields(pairs):
            row = dict(pairs)
            if len(row) != len(pairs):
                raise ValueError('Duplicate native response field')
            return row

        try:
            if not raw.endswith(b'\n'):
                raise ValueError('Incomplete native response')
            reply = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_fields)
            if isinstance(reply, dict) and set(reply) == {'ok'}:
                row = reply['ok']
                if generation and row is not None:
                    if not _number(row, 1):
                        raise ValueError('Invalid native STAT generation')
                elif stat and row is not None:
                    if not _valid_row(row):
                        raise ValueError('Invalid native STAT response')
                return row
            if not isinstance(reply, dict) or set(reply) != {'error'}:
                raise ValueError('Invalid native response')
            wire = reply['error']
            fields = {'errno', 'operation', 'phase', 'source', *_COORDINATES}
            if not isinstance(wire, dict) or set(wire) not in (
                    fields, fields | {'membership_read'}, fields | {'descendant_repoll_errno'}, fields | {'registered_group_read'}):
                raise ValueError('Invalid native refusal')
            detail = copy_identity_diagnostic(dict({key: wire[key] for key in fields}, schema=3, complete=True),
                                              command=sample_command)
            if detail['operation'] in _SNAPSHOT_GROUP and not snapshot:
                raise ValueError('Unexpected snapshot group diagnostic')
            if detail['operation'] in _REGISTERED_GROUP and not _is_sample_command(sample_command):
                raise ValueError('Unexpected registered group diagnostic')
            if fields != set(wire) and not _is_sample_command(sample_command):
                raise ValueError('Unexpected sample diagnostic')
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            raise ObservationError(errno.EIO, origin='protocol') from None
        native = ObservationError(detail['errno'], detail, origin='native')
        if 'membership_read' in wire:
            try:
                membership = copy_membership_read(wire['membership_read'], detail)
                if membership['stage'] == 'enumerate':
                    valid = all(detail[key] == 0 for key in _COORDINATES)
                else:
                    valid = (0 < detail['pid'] <= 0xffffffff and detail['pid'] == detail['tid']
                             and detail['start'] == detail['task_start']
                             and (membership['stage'] == 'confirm-bound' or detail['start'] == 0))
                if not valid:
                    raise ValueError('Invalid membership coordinates')
                native.membership_read = membership
            except (ValueError, TypeError, KeyError):
                native.membership_incomplete = True
                native.add_note('Native membership diagnostic unavailable')
        elif 'registered_group_read' in wire:
            try:
                native.registered_group_read = copy_registered_group_read(wire['registered_group_read'], detail)
            except ValueError:
                native.registered_group_read_incomplete = True
                native.add_note('Native registered group read unavailable')
        elif 'descendant_repoll_errno' in wire:
            repoll = wire['descendant_repoll_errno']
            if (detail['operation'] == 'inventory' and detail['errno'] in (errno.ENOENT, errno.ESRCH)
                    and detail['phase'] == 'attribution' and detail['source'] in ('registered', 'descendant', 'known_identity')
                    and 0 < detail['pid'] <= 0x7fffffff and detail['pid'] == detail['tid']
                    and detail['start'] == detail['task_start'] and _number(repoll, 1) and repoll <= 4095):
                native.descendant_repoll_errno = repoll
            else:
                native.descendant_repoll_incomplete = True
                native.add_note('Native descendant pidfd repoll diagnostic unavailable')
        raise native

    def request(self, command):
        with self.lock:
            try:
                self.process.stdin.write(command.encode('ascii') + b'\n')
                self.process.stdin.flush()
                raw = self.process.stdout.readline(8 * 1024 * 1024)
            except (ValueError, OSError) as error:
                raise ObservationError(getattr(error, 'errno', None) or errno.EIO, origin='transport') from None
            generation = re.fullmatch(r'STAT [1-9][0-9]* GENERATION', command) is not None
            value = self._reply(raw, stat=command.startswith('STAT '), generation=generation,
                                snapshot=command == 'SNAPSHOT', sample_command=command)
            verb = command.partition(' ')[0]
            if verb in ('INIT', 'LEAF') and value is not True:
                raise ObservationError(errno.EIO, origin='protocol')
            if verb in ('TOKEN', 'QUIESCENT', 'REGISTER', 'ROOT', 'CHILD') and type(value) is not bool:
                raise ObservationError(errno.EIO, origin='protocol')
            return value

    def close(self):
        # QUIT reports checked close errors before reaping only our own child.
        with self.lock:
            if self.process.returncode is not None and self.process.stdin.closed:
                return
            try:
                output, _ = self.process.communicate(input=b'QUIT\n', timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.communicate()
                raise ObservationError(errno.ETIMEDOUT) from None
            if self.process.returncode or self._reply(output) is not True:
                raise ObservationError(errno.EIO)


_utilities = None
_utilities_lock = threading.Lock()


def _utility():
    global _utilities
    with _utilities_lock:
        if _utilities is None:
            _utilities = _Connection()
        return _utilities


def utility_pid():
    return _utilities.process.pid if _utilities is not None and _utilities.process.poll() is None else None


def close_utilities():
    global _utilities
    with _utilities_lock:
        if _utilities is not None:
            instance, _utilities = _utilities, None
            instance.close()


atexit.register(close_utilities)


def _id(value):
    if not _number(value, 1):
        raise ValueError('Invalid process identity')
    return str(value)


def _stat(channel, pid, tid=None):
    return channel.request('STAT ' + _id(pid) + ('' if tid is None else ' ' + _id(tid)))


def current_process(pid):
    return _stat(_utility(), pid)


def process_generation(pid):
    """Read the start tick of a leader already attributed by the caller's live inventory."""
    if not isinstance(pid, str) or not re.fullmatch(r'[1-9][0-9]*', pid):
        raise ValueError('Invalid process identity')
    return _utility().request('STAT ' + _id(int(pid)) + ' GENERATION')


def process_row(path):
    match = re.fullmatch(r'/proc/([1-9][0-9]*)(?:/task/([1-9][0-9]*))?/stat', str(path))
    if not match:
        raise ValueError('Unsupported process identity path')
    row = _stat(_utility(), int(match[1]), int(match[2]) if match[2] else None)
    if row is None:
        raise FileNotFoundError(errno.ENOENT, 'Process identity absent')
    return row


def same_process(pid, row):
    current = current_process(pid)
    return current is not None and current['start'] == row['start']


def snapshot():
    try:
        channel = _utility()
        rows = channel.request('SNAPSHOT')
    except ObservationError as error:
        # Keep the original native refusal. Only its six validated public
        # fields may accompany the exception in a test controller's traceback.
        if error.detail is not None:
            try:
                public = copy_diagnostic({k: error.detail[k] for k in
                                          ('schema', 'complete', 'errno', 'operation', 'phase', 'source')})
                error.add_note(json.dumps({'snapshot_failure': public}, separators=(',', ':')))
            except (KeyError, TypeError, ValueError):
                pass
        raise
    # The native census requires its own row. Keep that invariant across the
    # wire before cancellation witnesses use the table to follow descendants.
    if not isinstance(rows, dict) or str(channel.process.pid) not in rows:
        raise ObservationError(errno.EIO, origin='protocol')
    result = {}
    for key, row in rows.items():
        if not isinstance(key, str) or not re.fullmatch(r'[1-9][0-9]{0,9}', key) or not _valid_row(row):
            raise ObservationError(errno.EIO, origin='protocol')
        pid = int(key)
        if pid > 0x7fffffff:
            raise ObservationError(errno.EIO, origin='protocol')
        result[pid] = row
    return result


def threads_are_quiescent(pid, row):
    start = row['start']
    command = 'QUIESCENT ' + _id(pid) + ' ' + _id(start)
    try:
        return _utility().request(command)
    except ObservationError as first:
        # A fresh group check can fail after a successful census. Report its
        # operation without serializing the command or its private coordinates.
        if first.origin == 'native' and first.detail is not None:
            try:
                detail = copy_identity_diagnostic(first.detail, command=command)
                if (detail['complete'] and detail['errno'] == first.errno
                        and (detail['phase'], detail['source']) == ('query', 'unknown')
                        and tuple(detail[k] for k in _COORDINATES) == (pid, pid, start, start)):
                    public = {k: detail[k] for k in _DETAILS}
                    first.add_note(json.dumps({'quiescent_failure': public}, sort_keys=True,
                                              separators=(',', ':')))
            except BaseException:
                pass
        raise


def _note_runner_cleanup_error(first, secondary, operation):
    number = secondary.errno if isinstance(secondary, OSError) else None
    detail = f' (errno {number})' if type(number) is int else ''
    try:
        first.add_note(f'{operation} also failed{detail}.')
    except BaseException:
        # Reporting a cleanup error must not prevent the next rescue step.
        pass


@contextmanager
def runner_fixture_cleanup():
    """Let an outstanding runner or observation error remain primary during cleanup."""
    first = sys.exception()
    try:
        yield
    except BaseException as secondary:
        if first is None:
            raise
        _note_runner_cleanup_error(first, secondary, 'Runner fixture cleanup')


def abort_runner_fixture_session(process):
    """Rescue a private session as its sole reaper. Return drained stderr or None on failure."""
    if process.returncode is not None:
        return None
    # start_new_session makes the child its own group leader. Keep it
    # unreaped until signalling ends, including if it exited during capture.
    owned = False
    with runner_fixture_cleanup():
        if signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
            raise ChildProcessError(errno.ECHILD, 'Uncertain fixture child ownership')
        os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        owned = True
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    with runner_fixture_cleanup():
        return process.communicate(timeout=5)[1]
    with runner_fixture_cleanup():
        if owned and process.returncode is None:
            os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            process.kill()
    with runner_fixture_cleanup():
        process.wait(timeout=5)
    if process.stderr is not None:
        with runner_fixture_cleanup():
            process.stderr.close()
    return None


def _release_runner_resources(primary, releases):
    """Attempt every release, retaining the first error even during cancellation."""
    first = primary
    for operation, release in releases:
        try:
            release()
        except BaseException as error:
            if first is None:
                first = error
            else:
                _note_runner_cleanup_error(first, error, operation)
    if primary is None and first is not None:
        raise first


@contextmanager
def runner_fixture_directory(directory):
    """Release the observer and its private fixture directory in order, preserving the first error."""
    primary = None
    try:
        yield directory.name
    except BaseException as error:
        primary = error
        raise
    finally:
        _release_runner_resources(primary, (
            ('Runner fixture observer shutdown', close_utilities),
            ('Runner fixture directory cleanup', directory.cleanup),
        ))


def _drain_runner_orphans():
    """Reap only in a dedicated subreaper with no concurrent waiter."""
    deadline = time.monotonic() + 2
    children = Path(f'/proc/self/task/{os.getpid()}/children')
    rescued = False
    while time.monotonic() < deadline:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            if rescued:
                raise AssertionError('Runner left children for the fixture to rescue') from None
            return
        # A group-wide KILL can leave a waitable zombie when the supervisor
        # exits first. Collecting that status requires no rescue signal.
        if pid:
            continue
        # A dying parent may transfer another generation to us. Only signal
        # direct children, keeping their PIDs reserved until the next reap.
        for field in children.read_bytes().split():
            child = int(field)
            if child <= 0:
                raise ValueError('Invalid adopted child PID')
            try:
                pending = os.waitid(os.P_PID, child, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                if pending is None:
                    os.kill(child, signal.SIGKILL)
                    rescued = True
            except (ChildProcessError, ProcessLookupError):
                continue
        time.sleep(0.005)
    raise TimeoutError('Runner fixture child cleanup did not reach ECHILD')


@contextmanager
def isolated_runner_process(command, *, env, text=False, start_new_session=False):
    """Run one workload in an otherwise childless, single-threaded test subreaper."""
    if threading.active_count() != 1 or signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise RuntimeError('Uncertain runner fixture wait ownership')
    try:
        os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        pass
    else:
        raise RuntimeError('Runner fixture already owns another process')
    process = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=text, start_new_session=start_new_session)
    primary = None
    try:
        yield process
        if process.returncode is None:
            raise AssertionError('Runner status was not collected')
    except BaseException as error:
        primary = error
        raise
    finally:
        releases = []
        if process.returncode is None:
            releases.extend((('Runner kill', process.kill),
                             ('Runner wait', lambda: process.wait(timeout=3))))
        if process.stdout is not None:
            releases.append(('Runner stdout close', process.stdout.close))
        if process.stderr is not None:
            releases.append(('Runner stderr close', process.stderr.close))
        releases.append(('Runner autonomous shutdown', _drain_runner_orphans))
        _release_runner_resources(primary, releases)


def token_process_is_live(pid, marker):
    return _utility().request('TOKEN ' + _id(pid) + ' ' + marker.hex())


class Observer:
    """One qualification session. The native observer owns all attribution and kernel state."""
    def __init__(self, token, *, marker_name='YTDLP_QUALIFICATION_TOKEN', allow_external=True,
                 diagnostics=False, identity_diagnostics=False):
        if identity_diagnostics and not diagnostics:
            raise ValueError('Identity diagnostics require observer diagnostics')
        self.marker = os.fsencode(marker_name + '=' + token)
        self.known = set()
        self.external = set()
        self.leaks = set()
        self.error = None
        self.diagnostics_enabled = diagnostics
        self.identity_diagnostics_enabled = identity_diagnostics
        self.diagnostics_incomplete = False
        self._connection = None
        self._closed = False
        self._allow_external = bool(allow_external)
        self._lock = threading.RLock()

    def _channel(self):
        if self._closed:
            raise ObservationError(errno.EBADF)
        if self._connection is None:
            channel = self._connection = _Connection()
            try:
                channel.request('INIT ' + self.marker.hex() + ' ' + str(int(self._allow_external)))
            except BaseException as initial:
                self._connection = None
                try:
                    channel.close()
                except OSError as secondary:
                    raise initial from secondary
                raise
        return self._connection

    def stat(self, pid):
        with self._lock:
            return _stat(self._channel(), pid)

    def register_root(self, pid, start):
        with self._lock:
            return self._channel().request('ROOT ' + _id(pid) + ' ' + _id(start))

    def quiescent(self, pid, start):
        with self._lock:
            return self._channel().request('QUIESCENT ' + _id(pid) + ' ' + _id(start))

    def _admit(self, verb, pid, start):
        with self._lock:
            if self.error is not None:
                raise self.error
            try:
                return self._channel().request(verb + ' ' + _id(pid) + ' ' + _id(start))
            except OSError as error:
                self.error = error
                raise

    def register(self, pid, start):
        """Authenticate the launch marker at a private fixture barrier."""
        return self._admit('REGISTER', pid, start)

    def claim(self, pid):
        row = self.stat(pid)
        if row is None or not self.register(pid, row['start']):
            raise ObservationError(errno.ESRCH)

    def child(self, process):
        """The owner retains its unreaped Popen while Rust authenticates the parent edge."""
        row = self.stat(process.pid)
        if process.returncode is not None or row is None or not self._admit('CHILD', process.pid, row['start']):
            raise ObservationError(errno.ESRCH)

    def use_leaf(self, label):
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", label):
            raise ObservationError(errno.EINVAL)
        mounts = {}
        for line in Path('/proc/self/mountinfo').read_text().splitlines():
            record, filesystem = line.split(' - ', 1)
            if filesystem.split()[0] == 'cgroup2':
                fields = record.split()
                mounts[fields[4]] = (fields[2], Path(fields[3]), fields[5].split(','))
        root = '/qualification/trials/' + label
        members, events = mounts.get(root + '/members'), mounts.get(root + '/events')
        if (not members or not events or members[0] != events[0]
                or members[1].parent != events[1].parent or members[1].parent.name != label
                or members[1].name != 'cgroup.procs' or events[1].name != 'cgroup.events'
                or any('ro' not in item[2] for item in mounts.values())):
            raise ObservationError(errno.EINVAL)
        with self._lock:
            self._channel().request('LEAF ' + label)


    def sample(self, *, result_engine=None, admitted_result=None):
        with self._lock:
            if self.error is not None:
                raise self.error
            try:
                command = 'SAMPLE'
                if result_engine is not None:
                    command = 'SAMPLE_RESULT ' + os.fsencode(result_engine).hex()
                if admitted_result is not None:
                    if result_engine is None:
                        raise ValueError('A previously admitted result requires the engine query')
                    command += ' ' + os.fsencode(admitted_result).hex()
                if len(command) + 1 > 16384:
                    raise ValueError('Observer request exceeds the native frame bound')
                state = self._channel().request(command)
                if not isinstance(state, dict):
                    raise ObservationError(errno.EIO, origin='protocol')
                self.leaks.update(_identities(state.get('url_in_argv')))
                known, external = _identities(state.get('known')), _identities(state.get('external'))
                _validate_sample(state, known, external, result_query=result_engine is not None)
                if result_engine is not None:
                    _validate_result_candidates(state, admitted_result is not None)
                self.known, self.external = known, external
                del state['known'], state['external']
                state['url_in_argv'] = sorted(self.leaks)
                return state
            except OSError as error:
                self.error = error
                if self._connection is not None and getattr(error, 'detail', None) is not None:
                    if self.diagnostics_enabled and (getattr(error, 'membership_incomplete', False)
                                                     or getattr(error, 'registered_group_read_incomplete', False)
                                                     or getattr(error, 'descendant_repoll_incomplete', False)):
                        self.diagnostics_incomplete = True
                    if self.diagnostics_enabled and error.detail.get('operation') == 'cmdline_read':
                        try:
                            read = copy_cmdline_read(self._connection.request('CMDLINE_FAILURE'))
                            task = 'leader' if error.detail['pid'] == error.detail['tid'] else 'thread'
                            if read['task'] != task:
                                raise ValueError('Native task role changed')
                            error.cmdline_read = read
                        except (OSError, ValueError, TypeError, KeyError):
                            self.diagnostics_incomplete = True
                            error.add_note('Native command-line read diagnostic unavailable')
                    # Keep positive observations across an incomplete sample. These
                    # identities convey neither a clean verdict nor signal authority.
                    try:
                        self.leaks.update(_identities(self._connection.request('URL_FINDINGS')))
                    except (OSError, ValueError, TypeError):
                        self.diagnostics_incomplete = True
                        error.add_note('Native positive observation inventory unavailable')
                    try:
                        self.known = _identities(self._connection.request('KNOWN'))
                    except (OSError, ValueError, TypeError):
                        self.diagnostics_incomplete = True
                        error.add_note('Native authenticated identity inventory unavailable')
                raise

    def diagnostic_failure(self, error):
        if self.diagnostics_enabled and error is self.error and getattr(error, 'detail', None) is not None:
            return copy_diagnostic({k: error.detail[k] for k in _DETAILS})
        self.diagnostics_incomplete = True
        return dict(schema=3, complete=False, operation='protocol', phase='protocol',
                    errno=(error.errno if isinstance(error, OSError) and _number(error.errno, 1) else errno.EIO),
                    source='unknown')

    def identity_failure(self, error):
        if self.identity_diagnostics_enabled and error is self.error and getattr(error, 'detail', None) is not None:
            return copy_identity_diagnostic(error.detail)
        return dict(self.diagnostic_failure(error), pid=0, tid=0, start=0, task_start=0)

    def close(self):
        if not self._lock.acquire(timeout=3):
            # A stuck native read must not deadlock Watch cleanup after its join
            # deadline. Terminating this privately owned helper invalidates the
            # sample; it grants no authority over an application process.
            channel = self._connection
            if channel is not None:
                channel.process.kill()
            if not self._lock.acquire(timeout=3):
                raise ObservationError(errno.ETIMEDOUT)
        try:
            self._closed = True
            if self._connection is not None:
                channel, self._connection = self._connection, None
                try:
                    channel.close()
                except OSError as secondary:
                    if self.error is not None:
                        raise self.error from secondary
                    raise
        finally:
            self._lock.release()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('evidence', type=Path)
    parser.add_argument('stop', type=Path)
    parser.add_argument('session_pid', type=Path)
    parser.add_argument('viewer_pid', type=Path)
    args = parser.parse_args()
    token = sys.stdin.buffer.readline(256)
    if not token.endswith(b'\n') or not token.strip():
        parser.error('Missing private fixture marker')
    observer = Observer(token[:-1].decode('ascii'))
    try:
        with (args.evidence / 'process-topology.jsonl').open('a') as log:
            admitted = set()
            while True:
                stopping = args.stop.exists()
                for path in (args.session_pid, args.viewer_pid):
                    if path not in admitted and path.exists():
                        text = path.read_text().strip()
                        if text:
                            observer.claim(int(text))
                            admitted.add(path)
                if args.session_pid not in admitted:
                    if stopping:
                        raise ObservationError(errno.ESRCH)
                    time.sleep(0.05)
                    continue
                state = observer.sample()
                log.write(json.dumps(state) + '\n')
                log.flush()
                temporary = args.evidence / '.processes-current.tmp'
                temporary.write_text(json.dumps(state))
                os.replace(temporary, args.evidence / 'processes-current.json')
                if stopping:
                    break
                time.sleep(0.05)
    except BaseException as primary:
        try:
            observer.close()
        except OSError as secondary:
            if secondary is not primary:
                primary.add_note('Observer shutdown also failed')
        raise
    else:
        observer.close()


if __name__ == '__main__':
    main()
