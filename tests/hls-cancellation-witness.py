# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui tests/hls-cancellation-witness.py.

Hold one real fragment retry and independently verify its owned consumers.
The sequential fixture controller subreaps, but never harvests before verdict.
No argument or environment contents are retained in evidence or diagnostics.
"""

import ctypes
from contextlib import contextmanager
import errno
import importlib.util
import json
import os
from pathlib import Path
import select
import socket
import stat
import struct
import time

spec = importlib.util.spec_from_file_location(
    'hls_process_observer', Path(__file__).with_name('process-observer.py'))
observer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(observer)


def identity(pid):
    path = Path(f'/proc/{pid}/stat')
    try:
        return observer.process_row(path)
    except FileNotFoundError:
        return None
    except ProcessLookupError:
        # procfs can report ESRCH while a stat file opened for reading races
        # with task exit. Reopen once: only a now-missing path confirms
        # disappearance; a repeated or different read error remains unknown.
        try:
            return observer.process_row(path)
        except FileNotFoundError:
            return None


def held_group_exited(descriptor, *, origin):
    """Return None when this generation has no retained pidfd."""
    if descriptor is None:
        return None
    poller = select.poll()
    poller.register(descriptor, select.POLLIN)
    events = poller.poll(0)
    if events and events not in ([(descriptor, select.POLLIN)],
                                 [(descriptor, select.POLLIN | select.POLLHUP)]):
        raise observer.ObservationError(errno.EIO, origin=origin)
    return bool(events)


def note_capture_stage(first, capture_after_term):
    """Only recurring capture samples have a known order against the nominal send."""
    if type(capture_after_term) is bool:
        try:
            stage = 'after-nominal-term-return' if capture_after_term else 'before-nominal-term-return'
            first.add_note('{"hls_capture_loop":"' + stage + '"}')
        except BaseException:
            pass


def note_selected_stat(first, pid):
    """Report a refused leader STAT without publishing the process coordinates."""
    if first.origin != 'native' or first.detail is None:
        return
    try:
        detail = observer.copy_identity_diagnostic(first.detail)
        if (detail['complete'] and detail['errno'] == first.errno
                and (detail['phase'], detail['source']) == ('query', 'unknown')
                and (detail['pid'], detail['tid'], detail['start'], detail['task_start']) == (pid, pid, 0, 0)
                and (detail['operation'] in ('group_open', 'stat', 'close', 'limit', 'identity')
                     or detail['operation'].startswith('stat_'))):
            public = {key: detail[key] for key in ('schema', 'complete', 'errno', 'operation', 'phase', 'source')}
            first.add_note(json.dumps({'hls_selected_stat': public}, sort_keys=True, separators=(',', ':')))
    except BaseException:
        # Keep the observation error even if formatting the diagnostic fails.
        pass


def direct_children():
    children = set()
    for task in Path('/proc/self/task').iterdir():
        children.update(map(int, (task / 'children').read_text().split()))
    # This one child is owned by the identity client and has no fixture marker.
    children.discard(observer.utility_pid())
    return children


def cleanup_note(primary, phase, secondary):
    number = getattr(secondary, 'errno', None)
    number = number if type(number) is int and 1 <= number <= 4095 else None
    primary.add_note(f'HLS cleanup also failed ({phase}, errno {number})')


@contextmanager
def cleanup_steps(primary=None):
    first = primary

    def attempt(phase, operation, *args):
        nonlocal first
        try:
            operation(*args)
        except BaseException as error:
            if first is None:
                first = error
            else:
                cleanup_note(first, phase, error)

    yield attempt
    if first is not primary:
        raise first


class ReplacedFixtureEntry(AssertionError):
    """The cleanup path now names a different filesystem entry."""


def remove_created(path, identity):
    if identity is None:
        return
    try:
        current = path.lstat()
    except FileNotFoundError:
        return
    if not os.path.samestat(identity, current):
        raise ReplacedFixtureEntry('HLS fixture entry was replaced')
    path.unlink()


class CancellationWitness:
    """One engine invocation; no concurrent launches share this controller."""

    def __init__(self, root, fragment, executable, server_pid, *, token=None, result=None, output=None):
        self.root = Path(root)
        self.executable = os.fsencode(executable)
        self.result = Path(result) if result is not None else self.root / 'result'
        self.output = Path(output) if output is not None else self.root / 'output'
        self.token = token or os.urandom(24).hex()
        self.marker = b'YTDLP_QUALIFICATION_TOKEN=' + self.token.encode()
        self.records = {}
        self.descriptors = {}
        self.engine = None
        self.consumer = None
        self.descendants_at_signal = ()
        self.completed = False
        self.request_time = None
        self.connection = None
        self.frame = bytearray()
        self.server_pid = server_pid
        server = identity(server_pid)
        if server is None:
            raise AssertionError('HLS fixture server identity is unavailable')
        self.server_start = server['start']
        if direct_children():
            raise AssertionError('HLS witness requires an idle sequential controller')
        self.libc = ctypes.CDLL(None, use_errno=True)
        previous = ctypes.c_int()
        if self.libc.prctl(37, ctypes.byref(previous), 0, 0, 0):
            raise OSError('HLS witness cannot inspect subreaper state')
        self.previous_subreaper = previous.value
        self.address = self.root / 'hls-cancel.sock'
        self.configuration = self.root / 'hls-cancel.json'
        self.listener = None
        self.closed = False
        self.address_identity = self.configuration_identity = None
        descriptor = stream = None
        if self.libc.prctl(36, 1, 0, 0, 0):
            raise OSError('HLS witness cannot establish subreaping')
        try:
            self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.listener.bind(str(self.address))
            bound = self.address.lstat()
            if not stat.S_ISSOCK(bound.st_mode):
                raise AssertionError('HLS socket identity changed during admission')
            self.address_identity = bound
            self.address.chmod(0o600, follow_symlinks=False)
            self.listener.listen(1)
            self.listener.setblocking(False)
            descriptor = os.open(self.configuration, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            self.configuration_identity = os.fstat(descriptor)
            stream = os.fdopen(descriptor, 'w', closefd=False)
            json.dump({'fragment': fragment, 'socket': str(self.address)}, stream)
            closing_stream, stream = stream, None
            closing_stream.close()
            self.started = time.monotonic_ns()
            closing_fd, descriptor = descriptor, None
            os.close(closing_fd)
        except BaseException as primary:
            # Keep the live descriptors through the path identity checks.
            with cleanup_steps(primary) as attempt:
                if stream is not None:
                    attempt('configuration stream', stream.close)
                attempt('configuration entry', remove_created, self.configuration, self.configuration_identity)
                if descriptor is not None:
                    attempt('configuration descriptor', os.close, descriptor)
                attempt('socket entry', remove_created, self.address, self.address_identity)
                if self.listener is not None:
                    attempt('listener', self.listener.close)
                if not self.previous_subreaper:
                    attempt('subreaper', self.restore_subreaper)
            raise

    def environment(self, environment):
        return dict(environment, YTDLP_QUALIFICATION_TOKEN=self.token)

    def register(self, process):
        row = identity(process.pid)
        if row is None or row['parent'] != os.getpid():
            raise AssertionError('HLS engine launch identity is unavailable')
        self.engine = process.pid, row['start']
        self.sample()

    def remember(self, pid, row):
        key = pid, row['start']
        if key not in self.records:
            if len(self.records) >= 1024:
                raise AssertionError('HLS process inventory exceeds its bound')
            try:
                descriptor = os.pidfd_open(pid)
            except ProcessLookupError:
                if identity(pid) is None:
                    return
                raise AssertionError('HLS process identity changed during acquisition') from None
            try:
                current = identity(pid)
                if current is not None and current['start'] != row['start']:
                    raise AssertionError('HLS process identity changed during acquisition')
            except BaseException as primary:
                try:
                    os.close(descriptor)
                except OSError as secondary:
                    cleanup_note(primary, 'identity handle close', secondary)
                raise
            if current is None:
                os.close(descriptor)
                return
            self.descriptors[key] = descriptor
        self.records[key] = dict(row)

    def sample(self, *, capture_after_term=None):
        try:
            rows = observer.snapshot()
        except observer.ObservationError as first:
            note_capture_stage(first, capture_after_term)
            raise
        # A detached worker that outlives its parent is adopted here, even if
        # its marker is unreadable or was removed before our first sample.
        # The controller launches only this engine, never unrelated children.
        selected = set()
        for pid in direct_children():
            row = identity(pid)
            if row is None:
                continue
            if row['parent'] != os.getpid():
                raise AssertionError('HLS adopted-child identity is inconsistent')
            rows[pid] = row
            selected.add(pid)
        selected.update(pid for pid, row in rows.items()
                        if (pid, row['start']) in self.records)
        changed = True
        while changed:
            children = {pid for pid, row in rows.items() if row['parent'] in selected}
            changed = bool(children - selected)
            selected.update(children)
        live = {}
        for pid in selected:
            row = rows[pid]
            self.remember(pid, row)
            try:
                current = identity(pid)
            except observer.ObservationError as first:
                note_selected_stat(first, pid)
                note_capture_stage(first, capture_after_term)
                raise
            if current is None:
                continue
            if current['start'] != row['start']:
                raise AssertionError('HLS attributed process identity is uncertain')
            try:
                # While the engine is reaping children, avoid rebinding a group
                # we just revalidated. Admission and both final censuses still
                # require fresh group checks.
                quiet = None
                if capture_after_term is True:
                    descriptor = self.descriptors.get((pid, current['start']))
                    quiet = held_group_exited(descriptor, origin='capture-pidfd')
                if quiet is None:
                    quiet = observer.threads_are_quiescent(pid, current)
            except observer.ObservationError as first:
                note_capture_stage(first, capture_after_term)
                raise
            if not quiet:
                live[pid] = current
        return live

    def ready(self):
        if self.connection is None:
            try:
                connection, _ = self.listener.accept()
            except BlockingIOError:
                return False
            try:
                peer_pid, _, _ = struct.unpack('3i', connection.getsockopt(
                    socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i')))
                current = identity(peer_pid)
                if (peer_pid != self.server_pid or current is None
                        or current['start'] != self.server_start):
                    raise AssertionError('HLS retry barrier has an unexpected peer')
                connection.setblocking(False)
            except BaseException as primary:
                with cleanup_steps(primary) as attempt:
                    attempt('unadmitted connection', connection.close)
                raise
            self.connection = connection
        if self.request_time is None:
            try:
                data = self.connection.recv(64)
            except BlockingIOError:
                return False
            self.frame.extend(data)
            if not data or len(self.frame) > 32:
                raise AssertionError('HLS retry barrier frame is incomplete')
            if not self.frame.endswith(b'\n'):
                return False
            if not self.frame.startswith(b'RETRY ') or not self.frame[6:-1].isdigit():
                raise AssertionError('HLS retry barrier frame is invalid')
            self.request_time = int(self.frame[6:-1])
            if not self.started <= self.request_time <= time.monotonic_ns():
                raise AssertionError('HLS retry barrier chronology is invalid')
        if self.connection in select.select([self.connection], [], [], 0)[0]:
            raise AssertionError('HLS retry barrier closed before cancellation')
        return True

    def before_signal(self, process):
        if not self.ready():
            raise AssertionError('HLS cancellation preceded the active retry')
        live = self.sample()
        engine = live.get(process.pid)
        if engine is None or (process.pid, engine['start']) != self.engine:
            raise AssertionError('HLS engine identity changed before cancellation')
        consumers = []
        for pid, row in live.items():
            # Ownership comes from ancestry/adoption, never a marker or UID.
            try:
                with Path(f'/proc/{pid}/cmdline').open('rb') as stream:
                    arguments = stream.read(65537)
            except (FileNotFoundError, ProcessLookupError):
                if identity(pid) is None:
                    continue
                raise AssertionError('HLS attributed command remains unreadable') from None
            if len(arguments) > 65536:
                raise AssertionError('HLS command observation exceeds its bound')
            arguments = arguments.split(b'\0')
            if self.executable not in arguments[:3]:
                continue
            if b'--load-info-json' not in arguments or b'--dump-single-json' in arguments:
                continue
            with Path(f'/proc/{pid}/environ').open('rb') as stream:
                environment = stream.read(65537)
            if len(environment) > 65536:
                raise AssertionError('HLS fixture identity observation exceeds its bound')
            environment = environment.split(b'\0')
            if self.marker not in environment:
                raise AssertionError('HLS native consumer lost its fixture identity')
            current = identity(pid)
            if current is None or any(current[key] != row[key]
                                      for key in ('start', 'parent', 'group', 'session')):
                raise AssertionError('HLS native consumer identity is inconsistent')
            leader = live.get(row['session'])
            if (leader is None or row['group'] != row['session']
                    or leader['group'] != row['session'] or leader['session'] != row['session']):
                raise AssertionError('HLS native consumer has no live supervised session')
            chain, parent = set(), pid
            while parent != process.pid:
                if parent in chain or parent not in live:
                    raise AssertionError('HLS native consumer has no live engine ancestry')
                current = identity(parent)
                if current is None or any(current[key] != live[parent][key]
                                          for key in ('start', 'parent', 'group', 'session')):
                    raise AssertionError('HLS supervised ancestry changed before cancellation')
                chain.add(parent)
                parent = live[parent]['parent']
            consumers.append((pid, row['start']))
        if len(consumers) != 1:
            raise AssertionError('HLS cancellation requires one active native consumer')
        self.consumer = consumers[0]
        self.descendants_at_signal = tuple((pid, row['start']) for pid, row in live.items()
                                           if pid != process.pid)
        return [(pid, str(start)) for pid, start in self.descendants_at_signal]

    def quiescent(self):
        # Reparenting is complete when a parent exits; the second full sample
        # must also find every adopted descendant stopped before fixture release.
        previous = None
        for _ in range(2):
            if self.sample():
                return False
            current = set(self.records)
            if previous is not None and current != previous:
                return False
            previous = current
        for descriptor in self.descriptors.values():
            poller = select.poll()
            poller.register(descriptor, select.POLLIN)
            events = poller.poll(0)
            if (not events or any(not mask & select.POLLIN
                                  or mask & (select.POLLERR | select.POLLNVAL)
                                  for _, mask in events)):
                return False
        # Reconcile the generations captured at the retry before admitting
        # completion or releasing the preservation marker after a failure.
        for pid, start in self.descendants_at_signal:
            row = identity(pid)
            if row is not None and row['start'] == start and not observer.threads_are_quiescent(pid, row):
                return False
        return True

    def verify_completed(self, process, stdout, stderr):
        if not self.descendants_at_signal or self.consumer is None:
            raise AssertionError('HLS engine ended before an observed retry cancellation')
        if process.returncode != 143:
            raise AssertionError('HLS cancellation did not preserve status 143')
        success_message = b'Download completed successfully.'
        try:
            # One bound consumer that has not exited already disproves completion.
            # Rescue still takes the full census, including adopted descendants.
            descriptor = self.descriptors.get(self.consumer)
            consumer_pending = held_group_exited(descriptor, origin='consumer-pidfd') is False
            quiet = not consumer_pending and self.quiescent()
        except observer.ObservationError as first:
            # communicate already delivered both streams. Retain the native refusal
            # while reporting only whether either captured stream contained the marker.
            try:
                if type(stdout) is bytes and type(stderr) is bytes:
                    seen = 'true' if success_message in stdout or success_message in stderr else 'false'
                    first.add_note('{"hls_terminal_quiescence":{"success_message":' + seen + '}}')
            except BaseException:
                pass
            raise
        if not quiet:
            raise AssertionError('HLS cancellation left an active or uncertain consumer')
        try:
            self.result.lstat()
        except FileNotFoundError:
            # A failed directory observation cannot prove that no media exists.
            with os.scandir(self.output) as entries:
                published = any(entry.name.endswith('.mkv') for entry in entries)
        else:
            published = True
        if published:
            raise AssertionError('HLS cancellation published a successful result')
        if success_message in stdout or success_message in stderr:
            raise AssertionError('HLS cancellation reported a successful download')
        self.completed = True

    def restore_fragment(self, saved, missing):
        if self.completed:
            Path(saved).rename(missing)

    def restore_subreaper(self):
        if self.libc.prctl(36, 0, 0, 0, 0):
            raise OSError(ctypes.get_errno(), 'HLS witness cannot restore subreaper state')

    def close(self, *, primary=None, restore=None):
        # A retained fragment, configuration and subreaper protect an uncertain
        # fixture. Even then our socket and pidfds must close exactly once.
        if self.closed:
            return
        self.closed = True
        with cleanup_steps(primary) as attempt:
            if restore is not None:
                attempt('fragment restoration', self.restore_fragment, *restore)
            if self.connection is not None:
                attempt('connection', self.connection.close)
            attempt('listener', self.listener.close)
            if self.completed:
                def reap(descriptor):
                    try:
                        os.waitid(os.P_PIDFD, descriptor, os.WEXITED | os.WNOHANG)
                    except ChildProcessError:
                        pass

                for (pid, _), descriptor in self.descriptors.items():
                    if self.engine is None or pid != self.engine[0]:
                        attempt('child wait', reap, descriptor)
                attempt('configuration entry', remove_created, self.configuration, self.configuration_identity)
                attempt('socket entry', remove_created, self.address, self.address_identity)
                if not self.previous_subreaper:
                    attempt('subreaper', self.restore_subreaper)
            for descriptor in self.descriptors.values():
                attempt('identity handle close', os.close, descriptor)
            self.descriptors.clear()
            attempt('observer utilities', observer.close_utilities)
