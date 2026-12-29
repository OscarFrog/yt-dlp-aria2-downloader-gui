# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui tests/multi-instance-real.py.

Qualify shared-destination GUI/CLI transfers with real media tools and local
barriers. Zenity responses are scripted unless the optional isolated X11 event
adapter is selected; neither mode claims human gestures.
"""

from contextlib import ExitStack
from datetime import datetime, timedelta
import fcntl
import hashlib
import http.server
import importlib.util
import json
import os
import platform
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time

PROJECT = Path(__file__).resolve().parent.parent
FIXTURE_FRAME_WIDTH, FIXTURE_FRAME_HEIGHT = 160, 90
spec = importlib.util.spec_from_file_location('observer', PROJECT / 'tests/process-observer.py')
observer_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(observer_module)


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def wait_until(predicate, message, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.02)
    raise AssertionError(message)


def decoded_hash(path):
    data = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(path),
                                    '-map', '0:v:0', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'])
    require(bool(data), 'Media decoder returned no video frames')
    require(len(data) % (FIXTURE_FRAME_WIDTH * FIXTURE_FRAME_HEIGHT * 3) == 0,
            'Media decoder returned an incomplete RGB frame')
    return hashlib.sha256(data).hexdigest()


def fixture_roots():
    # The runner's artifact directory may have shared, non-sticky ancestors.
    # Keep application HOME/XDG/media under the ordinary safe local /tmp root;
    # export only qualification evidence to the caller's requested TMPDIR.
    root = Path(tempfile.mkdtemp(prefix='shared-destination-real-', dir='/tmp'))
    evidence = root
    if Path(tempfile.gettempdir()).resolve() != Path('/tmp').resolve():
        evidence = Path(tempfile.mkdtemp(prefix='shared-destination-real-'))
    return root, evidence


def record_fixture_environment(root, evidence):
    chains = {}
    for name, path in (('workspace', root), ('evidence', evidence)):
        rows = []
        for ancestor in (path, *path.parents):
            info = ancestor.lstat()
            rows.append(dict(path=str(ancestor), uid=info.st_uid, gid=info.st_gid,
                             mode=oct(stat.S_IMODE(info.st_mode)), device=info.st_dev,
                             symlink=stat.S_ISLNK(info.st_mode),
                             filesystem=subprocess.check_output(
                                 ['stat', '-f', '--format=%T', '--', str(ancestor)], text=True).strip()))
        chains[name] = rows
    (root / 'fixture-environment.log').write_text(json.dumps(dict(
        python=sys.version, uid=os.getuid(), display_present=bool(os.environ.get('DISPLAY')),
        wayland_present=bool(os.environ.get('WAYLAND_DISPLAY')), ancestors=chains), indent=2) + '\n')
    (root / 'fixture-environment.log').chmod(0o600)


def preserve_fixture_evidence(root, evidence, labels):
    if root == evidence:
        return
    names = {'fixture-environment.log', 'fixture-tools.log', 'events.json', 'qualification-errors.json',
             'events-xwayland.log', 'events-bus.log', 'dialog-events.jsonl', 'fixture-cleanup.jsonl'}
    names.update(label + suffix for label in labels for suffix in
                 ('.log', '.dialogs.log', '.status.log', '.before-rescue.json', '.final-before-rescue.json'))
    for name in sorted(names):
        path = root / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        require(stat.S_ISREG(info.st_mode), 'fixture evidence must be a regular non-symlink file')
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as source:
            opened = os.fstat(source.fileno())
            require(stat.S_ISREG(opened.st_mode) and (opened.st_dev, opened.st_ino) ==
                    (info.st_dev, info.st_ino), 'fixture evidence identity changed before export')
            with os.fdopen(os.open(evidence / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                                   os.O_NOFOLLOW, 0o600), 'wb') as target:
                shutil.copyfileobj(source, target)


def terminal_observation(state):
    """Require the complete observer record before using it as evidence or rescue input."""
    require(isinstance(state, dict) and
            set(state) == {'monotonic_ns', 'live', 'zombies', 'url_in_argv'} and
            type(state.get('monotonic_ns')) is int and
            state['monotonic_ns'] >= 0 and isinstance(state.get('live'), dict) and
            isinstance(state.get('zombies'), list) and isinstance(state.get('url_in_argv'), list),
            'Incomplete terminal process observation')
    for pid, row in state['live'].items():
        require(isinstance(pid, str) and pid.isascii() and pid.isdecimal() and int(pid) > 0 and
                str(int(pid)) == pid and isinstance(row, dict) and
                set(row) == {'start', 'parent', 'group', 'session', 'state'} and
                all(type(row.get(key)) is int and row[key] >= 0
                    for key in ('start', 'parent', 'group', 'session')) and
                row.get('state') in ('R', 'S', 'D', 'Z', 'T', 't', 'X', 'x', 'K', 'W', 'P', 'I'),
                'Invalid terminal process identity')
    require(all(type(pid) is int and pid > 0 for pid in state['zombies']) and
            all(isinstance(identity, (list, tuple)) and len(identity) == 2 and
                type(identity[0]) is int and identity[0] > 0 and
                type(identity[1]) is int and identity[1] >= 0
                for identity in state['url_in_argv']), 'Invalid terminal observation identities')
    return state


def qualification_failure(failures, phase, label=None, error=None):
    """Keep failure order without exporting exception text or process contents."""
    record = dict(phase=phase, label=label)
    if error is not None:
        record['category'] = ('operating-system-error' if isinstance(error, OSError) else
                              'assertion' if isinstance(error, AssertionError) else
                              'interrupt' if isinstance(error, KeyboardInterrupt) else
                              'system-exit' if isinstance(error, SystemExit) else 'exception')
    number = getattr(error, 'errno', None)
    if type(number) is int and 0 < number < 4096:
        record['errno'] = number
    failures.append(record)


def finalize_fixture(root, evidence, processes, gates, server, dialogs, events, failures, *, server_serving=True):
    """Collect terminal verdicts before rescue, without abandoning other owned resources."""
    def attempt(phase, operation, label=None):
        try:
            operation()
        except BaseException as error:
            qualification_failure(failures, phase, label, error)

    attempt('events-write', lambda: (root / 'events.json').write_text(json.dumps(events, indent=2)))
    for label, process, obs, _ in processes:
        state = None
        try:
            state = terminal_observation(obs.sample())
        except BaseException as error:
            qualification_failure(failures, 'terminal-observation', label, error)
        if state is not None:
            if state['live']:
                qualification_failure(failures, 'terminal-live', label)
            if state['url_in_argv']:
                qualification_failure(failures, 'terminal-url', label)
            attempt('terminal-evidence', lambda: (root / f'{label}.final-before-rescue.json').write_text(
                json.dumps(state)), label)
        attempt('parent-evidence', lambda: (root / f'{label}.status.log').write_text(json.dumps(dict(
            monotonic_ns=time.monotonic_ns(), label=label, parent_status=process.poll(),
            event='parent-status-before-rescue')) + '\n'), label)
        attempt('parent-evidence-mode', lambda: (root / f'{label}.status.log').chmod(0o600), label)
        try:
            if process.poll() is None:
                qualification_failure(failures, 'terminal-parent', label)
                process.send_signal(signal.SIGTERM)
        except BaseException as error:
            qualification_failure(failures, 'parent-rescue', label, error)
        # A failed observation supplies no invented empty state or new rescue authority.
        if state is not None:
            for pid, row in state['live'].items():
                handle = None
                try:
                    try:
                        handle = os.pidfd_open(int(pid))
                    except ProcessLookupError:
                        continue
                    # The first sample predates handle acquisition. Only the
                    # same generation may receive a signal through this handle.
                    current = observer_module.current_process(int(pid))
                    if current and current['start'] == row['start']:
                        try:
                            signal.pidfd_send_signal(handle, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    elif current:
                        qualification_failure(failures, 'rescue-identity-changed', label)
                except BaseException as error:
                    qualification_failure(failures, 'descendant-rescue', label, error)
                finally:
                    if handle is not None:
                        attempt('descendant-rescue-close', lambda: os.close(handle), label)
        try:
            if process.poll() is None:
                process.wait(timeout=10)
        except BaseException as error:
            qualification_failure(failures, 'parent-wait', label, error)
        attempt('observer-close', obs.close, label)
    attempt('observer-utilities-close', observer_module.close_utilities)
    for gate in gates.values():
        attempt('gate-release', gate.set)
    if server is not None:
        if server_serving:
            attempt('server-shutdown', server.shutdown)
        attempt('server-close', server.server_close)
    if dialogs is not None:
        attempt('dialogs-close', dialogs.close)
    attempt('failure-evidence', lambda: (root / 'qualification-errors.json').write_text(
        json.dumps(failures, indent=2) + '\n'))
    attempt('evidence-export', lambda: preserve_fixture_evidence(
        root, evidence, [entry[0] for entry in processes]))
    # An export failure must remain recorded locally even when the destination failed.
    if failures:
        attempt('failure-evidence', lambda: (root / 'qualification-errors.json').write_text(
            json.dumps(failures, indent=2) + '\n'))



# The real-event launcher selects these paths independently of its event file.
# A TERM can reach stopping-owner before its progress process starts.
NATIVE_DIALOG_ACTIONS = {
    'entry-window-close': {'entry': 'window-close'}, 'entry-cancel': {'entry': 'cancel'},
    'cycle0-A': {'info': 'window-close'}, 'cycle1-A': {'info': 'window-close'},
    'cycle0-B': {'question': 'window-close'}, 'cycle0-C': {'question': 'window-close'},
    'cycle1-C': {'question': 'window-close'},
    'new-download': {'question': 'new-download', 'entry': 'window-close'},
    'stopping-owner': {},
}
NATIVE_PROGRESS = {'cycle0-A', 'cycle0-B', 'cycle0-C', 'cycle1-A', 'cycle1-C', 'new-download'}
NATIVE_PROGRESS_ACTIONS = {'cycle0-A': 'window-close', 'cycle1-A': 'cancel'}


def request_progress_closure(dialogs, label):
    """Bind the gesture to the progress window observed for this transfer."""
    window = dialogs.wait_window(label, 'progress')
    dialogs.progress_action(label, NATIVE_PROGRESS_ACTIONS[label], expected_window=window)


def validate_native_dialogs(rows, labels):
    """Reconcile native requests, responses and post-cleanup receipts after the selected GUIs exit."""
    expected = {f'qualification:{label}:{kind}': action for label in labels
                for kind, action in NATIVE_DIALOG_ACTIONS[label].items()}
    progress = {f'qualification:{label}:progress' for label in labels & NATIVE_PROGRESS}
    optional = {'qualification:stopping-owner:progress'} if 'stopping-owner' in labels else set()
    gestures = {f'qualification:{label}:progress': action for label, action in NATIVE_PROGRESS_ACTIONS.items()
                if label in labels}
    steps = ('dialog-request', 'input-action', 'dialog-action-complete', 'dialog-result', 'adapter-completed')
    require(rows and isinstance(rows[0], dict) and rows[0].get('event') == 'keyboard-readiness-before-dialogs',
            'native keyboard readiness missing')
    keyboard = rows[0]
    pairs, attempts = keyboard.get('completed_pairs'), keyboard.get('attempts')
    require(keyboard.get('title') == 'qualification:keyboard-readiness' and
            type(pairs) is int and type(attempts) is int and 2 <= pairs <= attempts,
            'native keyboard readiness incomplete')
    owners, chains, targets, execs, inputs = {}, {}, {}, {}, {}
    for row in rows[1:]:
        require(isinstance(row, dict), 'invalid native dialog event')
        ev, title, stamp = row.get('event'), row.get('title'), row.get('monotonic_ns')
        require(type(title) is str and type(stamp) is int and stamp > 0, 'invalid native dialog identity')
        require(ev not in ('adapter-failed-before-rescue', 'adapter-cleanup-failed'),
                'native adapter reported a failure')
        if ev == 'input-action':
            require(type(row.get('window')) is int and row['window'] > 0 and row.get('real_window') is True
                    and row.get('human_gesture') is False, 'native action target')
            if 'invocation' not in row:
                require(title in gestures and title not in inputs and row.get('action') == gestures[title],
                        'unexpected native progress gesture')
                inputs[title] = stamp
                continue
        token = row.get('invocation')
        require(type(token) is str and re.fullmatch('[0-9a-f]{32}', token), 'invalid native invocation')
        if ev in ('dialog-request', 'dialog-exec-request'):
            require(token not in owners, 'duplicate native invocation')
            owners[token] = title
        if ev == 'dialog-exec-request':
            require(title in progress | optional and title not in execs, 'unexpected native exec request')
            execs[title] = stamp
            continue
        require(title in expected, 'unexpected native dialog')
        chain = chains.setdefault(title, [])
        require(len(chain) < len(steps) and ev == steps[len(chain)] and owners.get(token) == title
                and (not chain or chain[-1][0] == token and chain[-1][1] <= stamp),
                'native dialog event sequence')
        if ev in ('dialog-request', 'input-action', 'dialog-action-complete'):
            require(row.get('action') == expected[title], 'native dialog action')
        if ev == 'input-action':
            targets[title] = row['window']
        elif ev == 'dialog-action-complete':
            require(type(row.get('window')) is int and row['window'] == targets[title], 'native action target')
        elif ev == 'dialog-result':
            new_download = expected[title] == 'new-download'
            require(type(row.get('status')) is int and row['status'] in ((0, 1) if new_download else (1,))
                    and row.get('selected_new_download') is new_download, 'native dialog response')
        chain.append((token, stamp))
    require(chains.keys() == expected.keys(), 'expected native dialog request missing')
    require(all(len(chain) == len(steps) for chain in chains.values()), 'native dialog acknowledgement missing')
    require(progress <= execs.keys(), 'expected native progress request missing')
    require(inputs.keys() == gestures.keys() and all(execs[title] <= stamp for title, stamp in inputs.items()),
            'native progress gesture missing or out of order')
    if 'new-download' in labels:
        require(chains['qualification:new-download:question'][-1][1] <=
                chains['qualification:new-download:entry'][0][1], 'native restart dialog order')


# The CI fixture has two coordination roots and the scripted-dialog matrix.
# Enumerate the expected children independently of whichever files survived.
CI_CHILDREN = {
    **{f'cycle{cycle}-{letter}': 143 if letter == 'A' else 0
       for cycle in range(3) for letter in 'ABCD'},
    'native-resumed': 0, 'conflict-owner': 143, 'conflict-other-url': 75,
    'conflict-other-profile': 75, 'after-conflict': 0, 'stopping-owner': 143,
    'stopping-independent': 0, 'stopping-contender': 75, 'stopping-relaunch': 0,
    'old-before-new-0': 75, 'old-before-new-1': 75, 'new-before-old': 0,
    'truncated-owner': 143, 'truncated-other': 75,
}
CI_DIALOGS = {'cycle0-A', 'cycle0-B', 'cycle0-C', 'cycle1-A', 'cycle1-C', 'stopping-owner'}
CI_PHASES = {
    'scenario', 'launch-log-close', 'events-write', 'terminal-observation', 'terminal-live', 'terminal-url',
    'terminal-evidence', 'parent-evidence', 'parent-evidence-mode', 'terminal-parent',
    'parent-rescue', 'rescue-identity-changed', 'descendant-rescue', 'descendant-rescue-close', 'parent-wait',
    'observer-close', 'observer-utilities-close',
    'gate-release', 'server-start-unmask', 'server-shutdown', 'server-close', 'dialogs-close', 'failure-evidence', 'evidence-export',
}
VERSION = r'[0-9]{4}\.[0-9]{1,2}\.[0-9]{1,2}(?:\.[0-9]+)?'
PASS_LINE = 'PASS: real shared-destination GUI/GUI, GUI/CLI, CLI conflicts, transfer/remux cancellation, D relaunch and decoded contents.'


def public_json(data):
    def unique(pairs):
        record = dict(pairs)
        require(len(record) == len(pairs), 'Duplicate evidence key')
        return record
    return json.loads(data, object_pairs_hook=unique)


def observed_time(value):
    return type(value) is int and 0 <= value < 2 ** 64


def public_events(rows, partial):
    kinds = {'launched', 'parent-exited', 'consumers-observed-quiescent', 'bytes-served-barrier',
             'closure-request', 'barrier-timeout', 'transfer-released', 'connection-closed',
             'consumer-stopped-with-open-fd', 'reservation-refused-before-last-access', 'staging-cleaned'}
    require(type(rows) is list, 'Invalid event list')
    by_label = {label: {} for label in CI_CHILDREN}
    for entry in rows:
        require(isinstance(entry, list) and len(entry) == 3, 'Invalid event record')
        ts, label, event = entry
        require(observed_time(ts) and isinstance(label, str) and label in CI_CHILDREN and
                isinstance(event, str) and event in kinds, 'Foreign event')
        by_label[label].setdefault(event, []).append(ts)
    if not partial:
        for label, status in CI_CHILDREN.items():
            events = by_label[label]
            required = ['launched', 'parent-exited', 'consumers-observed-quiescent']
            if status != 75:
                required.insert(1, 'bytes-served-barrier')
            if label.startswith('cycle') and label.endswith('-A'):
                required.insert(2, 'closure-request')
            if label == 'stopping-owner':
                required[2:2] = ['consumer-stopped-with-open-fd', 'closure-request',
                                 'reservation-refused-before-last-access']
                required.append('staging-cleaned')
            allowed = set(required)
            if status != 75:
                allowed.update(('transfer-released', 'connection-closed'))
            require(set(events) <= allowed, 'Contradictory scenario event')
            require(all(len(events.get(name, ())) == 1 for name in required if name != 'bytes-served-barrier') and
                    all(events.get(name) for name in required), 'Missing scenario or barrier evidence')
            times = [events[name][0] for name in required]
            require(times == sorted(times), 'Inconsistent scenario event order')
    return by_label


def public_dialogs(data, label, partial):
    # The writer appends a newline with each record. A parseable prefix can
    # still be a short write. Only complete records may enter the public log.
    complete, newline, tail = data.rpartition(b'\n')
    require(newline and (partial or not tail), 'Incomplete scripted dialog log')
    rows = [public_json(line) for line in complete.split(b'\n')]
    for row in rows:
        keys = {'monotonic_ns', 'label', 'event', 'dialog', 'status', 'dialog_error'}
        require(isinstance(row, dict) and set(row) in (keys, keys | {'dialog_error_sha256'}) and
                observed_time(row['monotonic_ns']) and row['label'] == label and
                row['event'] in ('dialog-opened', 'dialog-result', 'fixture-adapter-failed') and
                row['dialog'] in ('version', 'entry', 'file-selection', 'list', 'progress', 'question',
                                  'error', 'info', 'text-info', 'unknown') and
                (row['status'] is None if row['event'] == 'dialog-opened' else
                 type(row['status']) is int and 0 <= row['status'] <= 255), 'Invalid dialog evidence')
        if not partial:
            require(row['dialog_error'] is None and row['event'] != 'fixture-adapter-failed',
                    'Failed dialog in successful evidence')
        if row['dialog_error'] is not None:
            # Never publish free text. The original diagnostic remains private.
            row['dialog_error'] = '[REDACTED]'
        if 'dialog_error_sha256' in row:
            require(re.fullmatch('[0-9a-f]{64}', row['dialog_error_sha256']), 'Invalid dialog digest')
    if not partial:
        require(all(any(r['dialog'] == kind and r['event'] == 'dialog-result' and r['status'] == 0
                        for r in rows) for kind in ('entry', 'list', 'file-selection')) and
                any(r['dialog'] == 'progress' and r['event'] == 'dialog-opened' for r in rows),
                'Missing successful scripted dialog')
    return ''.join(json.dumps(row) + '\n' for row in rows)


def release_metadata(data):
    row = public_json(data)
    require(isinstance(row, dict) and set(row) == {'source', 'package_version', 'observed_at', 'requires_python'}
            and row['source'] == 'https://pypi.org/pypi/yt-dlp/json' and re.fullmatch(VERSION, row['package_version'])
            and re.fullmatch(r'[0-9T:.+-]{20,40}', row['observed_at'])
            and datetime.fromisoformat(row['observed_at']).utcoffset() == timedelta(0)
            and (row['requires_python'] is None or re.fullmatch(r'[0-9 .<>=!,~*]+', row['requires_python'])),
            'Unexpected stable release metadata')
    return row


def public_versions(text, stable, fixture):
    lines = text.splitlines()
    require(lines and release_metadata(lines[0]) == stable, 'Inconsistent tool metadata')
    # Publish parsed identities only; banners, compiler strings and arbitrary pip output stay private.
    number = r'[0-9]+(?:\.[0-9]+)*'
    ffversion = number + r'(?:-[0-9]+(?:\.fc[0-9]+)?)?'
    patterns = {'yt-dlp': 'yt-dlp: (' + VERSION + ')', 'deno': 'deno (' + number + r')(?: .*)?',
                'v8': 'v8 (' + number + '(?:-rusty)?)', 'typescript': 'typescript (' + number + ')',
                'aria2': 'aria2 version (' + number + ')', 'ffmpeg': 'ffmpeg version (' + ffversion + r')(?: .*)?',
                'ffprobe': 'ffprobe version (' + ffversion + r')(?: .*)?', 'curl_cffi': 'curl[-_]cffi==(' + number + ')',
                'yt-dlp-package': 'yt[-_]dlp==(' + VERSION + ')'}
    versions = {}
    for name, pattern in patterns.items():
        hits = [match[1] for line in lines[1:] if (match := re.fullmatch(pattern, line, flags=re.ASCII))]
        require(len(hits) == 1, 'Missing or ambiguous stable tool version')
        versions[name] = hits[0]
    # These transitive dependencies can change with the future stable wheel.
    # Preserve their numeric versions whenever present, without permitting arbitrary package text.
    for package in ('certifi', 'cffi', 'pycparser', 'pip'):
        rows = [line for line in lines[1:] if line.startswith(package + '==')]
        if rows:
            require(len(rows) == 1 and re.fullmatch(number, rows[0].removeprefix(package + '==')), 'Invalid package version')
            versions[package] = rows[0].removeprefix(package + '==')
    require(versions['yt-dlp-package'] == stable['package_version'] and
            tuple(map(int, versions['yt-dlp'].split('.'))) == tuple(map(int, stable['package_version'].split('.'))) and
            (fixture is None or (versions['yt-dlp'] == fixture['yt_dlp_version'] and
                                 versions['deno'] == fixture['deno_version'])), 'Stable runtime identity mismatch')
    return ''.join(f'{k}: {v}\n' for k, v in versions.items())


def read_public_input(directory, name):
    # Reject symlinks, devices, hard links and non-regular inputs before consuming bytes.
    st = os.stat(name, dir_fd=directory, follow_symlinks=False)
    require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.geteuid(),
            'Unsafe evidence file')
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=directory), 'rb') as f:
        opened = os.fstat(f.fileno())
        require((opened.st_dev, opened.st_ino) == (st.st_dev, st.st_ino) and
                stat.S_ISREG(opened.st_mode) and opened.st_nlink == 1, 'Evidence file replaced')
        data = f.read(1024 * 1024 + 1)
        require(len(data) <= 1024 * 1024, 'Oversize evidence')
    return data


def stage_evidence(source, output, *, partial=False, current_stable=False):
    """Build a fresh CI-only public bundle from typed evidence in a private completed job."""
    public = {}
    chronology = {}
    bound_fixture = False
    suffixes = ('.before-rescue.json', '.final-before-rescue.json', '.status.log')
    names = {label + suffix for label in CI_CHILDREN for suffix in suffixes}
    names.update(label + '.dialogs.log' for label in CI_DIALOGS)
    names.update(('events.json', 'qualification-errors.json', 'fixture-tools.log'))
    # Raw application output and filesystem/environment metadata never enter the public bundle.
    private_names = {'fixture-environment.log'} | {label + '.log' for label in CI_CHILDREN}
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    failures = (AssertionError, ValueError, OSError, TypeError, KeyError, RecursionError, OverflowError)

    def collect(directory, name, transform, key):
        try:
            result = transform(read_public_input(directory, name))
        except failures:
            if not partial:
                raise
            return None
        public[key] = result if isinstance(result, str) else json.dumps(result) + '\n'
        return result

    def qualification_log(raw, folders):
        nonlocal bound_fixture
        lines = raw.decode().splitlines()
        start = '=== Shared-destination real tools 1/1 ==='
        finish = r'Shared-destination real tools 1/1: (?:PASS \([0-9]+\.[0-9]{3}s\)|FAIL \(status [0-9]+, [0-9]+\.[0-9]{3}s\))'
        selected = [line for line in lines if line in (start, PASS_LINE, 'Qualification passed.',
                    'Qualification FAILED; evidence preserved.') or re.fullmatch(finish, line)]
        reported = [Path(line.removeprefix('Evidence: ')) for line in lines if line.startswith('Evidence: ')]
        bound_fixture = len(reported) == 1 and reported[0].is_absolute() and [reported[0].name] == folders
        if partial:
            # A failed job may leave multiple/stale or incomplete directories. A recognizable
            # filename or valid JSON cannot bind any such directory to the failed invocation.
            selected = [line for line in selected if line == start or 'FAIL' in line]
        else:
            require(bound_fixture, 'Summary belongs to a different fixture')
            require(len(selected) == 4 and selected[:3] == [start, PASS_LINE, 'Qualification passed.'] and
                    selected[-1].startswith('Shared-destination real tools 1/1: PASS (') and
                    selected[-1] == lines[-1], 'Missing qualification verdict')
        require(selected, 'No public qualification verdict')
        if bound_fixture:
            selected.insert(1, 'Evidence: ' + folders[0])
        return '\n'.join(selected) + '\n'

    def verify_piece(name, raw):
        if name.endswith('.dialogs.log'):
            return public_dialogs(raw, name.removesuffix('.dialogs.log'), partial)
        row = public_json(raw)
        if name == 'events.json':
            chronology.update(public_events(row, partial))
        elif name == 'fixture-tools.log':
            require(isinstance(row, dict) and set(row) == {'yt_dlp_version', 'yt_dlp_kind', 'deno_version', 'process_scope'} and
                    row['process_scope'] == 'authenticated-consumers' and
                    re.fullmatch(VERSION, row['yt_dlp_version']) and row['yt_dlp_kind'] in ('ELF', 'script-or-other')
                    and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', row['deno_version']) and
                    (current_stable or row['yt_dlp_version'] == '2026.11.23' and row['deno_version'] == '2.9.8'),
                    'Unexpected runtime identity')
        elif name == 'qualification-errors.json':
            require(isinstance(row, list) and (partial or not row), 'Fixture recorded qualification errors')
            for index, error in enumerate(row):
                require(isinstance(error, dict) and {'phase','label'} <= set(error) <= {'phase','label','category','errno'}
                        and error['phase'] in CI_PHASES and error['label'] in (None, *CI_CHILDREN)
                        and error.get('category') in (None, 'operating-system-error', 'assertion', 'interrupt',
                                                      'system-exit', 'exception') and
                        ('errno' not in error or type(error['errno']) is int and 0 < error['errno'] < 4096),
                        'Invalid diagnostic record')
                if error['phase'] == 'server-start-unmask':
                    require(index == 1 and row[0]['phase'] == 'scenario' and row[0]['label'] is None
                            and row[0].get('category') is not None and error['label'] is None
                            and error.get('category') is not None, 'Unbound server start signal restoration')
                if error['phase'] == 'launch-log-close':
                    require(index == 1 and row[0]['phase'] == 'scenario' and row[0]['label'] is None
                            and row[0].get('category') is not None and error['label'] in CI_CHILDREN
                            and error.get('category') == 'operating-system-error', 'Unbound launch close diagnostic')
        elif name.endswith('.status.log'):
            label = name.removesuffix('.status.log')
            require(isinstance(row, dict) and set(row) == {'monotonic_ns', 'label', 'parent_status', 'event'}
                    and observed_time(row['monotonic_ns']) and row['label'] == label
                    and row['event'] == 'parent-status-before-rescue' and
                    ((partial and row['parent_status'] is None) or type(row['parent_status']) is int and
                     (row['parent_status'] == CI_CHILDREN[label] or partial and -255 <= row['parent_status'] <= 255)),
                    'Invalid process exit evidence')
        else:
            terminal_observation(row)
            require(partial or (not row['live'] and not row['url_in_argv']), 'Adverse process observation')
        return row

    with ExitStack() as stack:
        root = os.open(source, directory_flags)
        stack.callback(os.close, root)
        entries = set(os.listdir(root))
        directories = [n for n in entries if re.fullmatch(r'shared-destination-real-[a-z0-9_]{8}', n)]
        root_files = {'qualification.log'} | ({'stable-resolution.json', 'tool-versions.log'} if current_stable else set())
        if not partial:
            require(len(directories) == 1 and entries == root_files | set(directories), 'Missing or foreign CI evidence')
        collect(root, 'qualification.log', lambda b: qualification_log(b, directories), 'qualification.log')
        fixture = None
        if bound_fixture:
            folder = directories[0]
            try:
                fd = os.open(folder, directory_flags, dir_fd=root)
            except OSError:
                if not partial:
                    raise
            else:
                stack.callback(os.close, fd)
                files = set(os.listdir(fd))
                if not partial:
                    require(files == names | private_names, 'Incomplete or foreign fixture evidence')
                    for name in private_names:
                        st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, 'Unsafe private diagnostic')
                for name in sorted(names & files):
                    value = collect(fd, name, lambda b: verify_piece(name, b), folder + '/' + name)
                    if name == 'fixture-tools.log':
                        fixture = value
                if not partial:
                    require(fixture is not None, 'Missing fixture version evidence')
                    for label in CI_CHILDREN:
                        before, final, status = (json.loads(public[folder + '/' + label + suffix])
                                                 for suffix in suffixes)
                        require(chronology[label]['parent-exited'][0] <= before['monotonic_ns'] <=
                                chronology[label]['consumers-observed-quiescent'][0] <= final['monotonic_ns'] <=
                                status['monotonic_ns'],
                                'Inconsistent process observation chronology')
        if current_stable:
            stable = collect(root, 'stable-resolution.json', release_metadata, 'stable-resolution.json')
            if stable is not None:
                collect(root, 'tool-versions.log', lambda b: public_versions(b.decode(), stable, fixture),
                        'tool-versions.log')
    require(public, 'No safe evidence available')
    output.mkdir(mode=0o700)
    for key, value in public.items():
        path = output / key
        if path.parent != output:
            path.parent.mkdir(mode=0o700, exist_ok=True)
        with path.open('x', encoding='utf-8') as target:
            target.write(value)



def write_scripted_zenity(path):
    program = '''import hashlib, json, os, re, sys, time
from pathlib import Path
os.umask(0o077)
args = sys.argv[1:]
label = os.environ['FIXTURE_LABEL']
if not re.fullmatch(r'[A-Za-z0-9_-]+', label):
    sys.exit(70)
kind = next((name for name in ('version', 'entry', 'file-selection', 'list', 'progress',
                              'question', 'error', 'info', 'text-info') if '--' + name in args), 'unknown')
dialog_text = next((value[7:] for value in args if value.startswith('--text=')), '')
is_error = kind == 'error' or (kind == 'question' and '--ok-label=View log' in args)
# Preserve only known application diagnostics, never arbitrary arguments,
# URLs, headers, diagnostic-file contents or user-entered values.
safe_errors = {
    'No safe application configuration directory is available.',
    'No safe application state directory is available.',
    'Unable to inspect setsid capabilities.',
    'This version of setsid does not support --wait.',
    'download-video.sh is missing or not executable.',
    'progress-monitor.sh is missing or not readable.',
    'The path must not contain line breaks.',
    'The selected folder is not writable.',
    'Unable to create the temporary working directory.',
    'Unable to create the private live diagnostic log.',
    'Unable to create the private progress pipe.',
    'The download is complete.',
}
dialog_error = None
if is_error:
    first_line = dialog_text.splitlines()[0] if dialog_text else ''
    if first_line in safe_errors or re.fullmatch(r"Required command '[a-zA-Z0-9_-]+' was not found[.]", first_line):
        dialog_error = first_line
    elif re.fullmatch(r'The download failed with status [0-9]+[.]', first_line):
        dialog_error = first_line
    else:
        dialog_error = '[REDACTED_UNRECOGNIZED_DIALOG_TEXT]'
def record(event, status=None):
    row = dict(monotonic_ns=time.monotonic_ns(), label=label, event=event, dialog=kind,
               status=status, dialog_error=dialog_error)
    if is_error:
        row['dialog_error_sha256'] = hashlib.sha256(dialog_text.encode()).hexdigest()
    target = Path(os.environ['FIXTURE_DIALOG_LOG_DIR']) / (label + '.dialogs.log')
    payload = (json.dumps(row) + '\\n').encode('utf-8')
    fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        if os.write(fd, payload) != len(payload):
            raise OSError('Incomplete scripted dialog record')
    except BaseException as primary:
        try:
            os.close(fd)
        except OSError:
            primary.add_note('Scripted dialog record close also failed')
        raise
    os.close(fd)
record('dialog-opened')
try:
    status = 0
    if kind == 'version': print('4.2.2')
    elif kind == 'entry': print(os.environ['FIXTURE_URL'])
    elif kind == 'file-selection': print(os.environ['FIXTURE_OUTPUT'])
    elif kind == 'list': print('Complete video (MKV)')
    elif kind == 'progress':
        for line in sys.stdin: pass
    elif kind == 'question': status = 1
    elif kind not in ('error', 'info', 'text-info'):
        raise RuntimeError('Unsupported scripted dialog')
    record('dialog-result', status)
except Exception as primary:
    try:
        record('fixture-adapter-failed', 70)
    except Exception:
        primary.add_note('Could not record the scripted dialog failure')
    else:
        sys.exit(70)
    raise
sys.exit(status)
'''
    # Even a trace-opening failure must not become Zenity's ordinary Cancel.
    path.write_text('#!/usr/bin/python3\nimport sys\ntry:\n' +
                    ''.join('    ' + line for line in program.splitlines(keepends=True)) +
                    '\nexcept Exception:\n    sys.stderr.write("Scripted Zenity fixture failed\\n")\n    sys.exit(70)\n')
    path.chmod(0o700)


def main():
    release = platform.freedesktop_os_release()
    require((release.get('ID'), release.get('VERSION_ID'), os.uname().machine) ==
            ('fedora', '45', 'x86_64') and
            subprocess.check_output(['rpm', '--eval', '%{_arch}'], text=True).strip() == 'x86_64',
            'Shared-destination qualification requires Fedora 45 x86_64')
    root, evidence = fixture_roots()
    print(f'Evidence: {evidence}', flush=True)
    if root != evidence:
        print(f'Private fixture: {root}', flush=True)
    events = []
    processes = []
    gates = {}
    active = set()
    media = {}
    expected_final = {}
    succeeded = False
    failures = []
    launch_log_failure = None
    dialogs = None

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            label = self.path.split('/')[-1].split('.')[0]
            if label not in media:
                self.send_error(404)
                return
            content = media[label].read_bytes()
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
                prefix_size = min(256 * 1024, (len(content) - start) // 2)
                self.wfile.write(content[start:start + prefix_size])
                self.wfile.flush()
                active.add(label)
                events.append((time.monotonic_ns(), label, 'bytes-served-barrier'))
                if not gates[label].wait(60):
                    events.append((time.monotonic_ns(), label, 'barrier-timeout'))
                    self.close_connection = True
                    return
                self.wfile.write(content[start + prefix_size:])
                self.wfile.flush()
                events.append((time.monotonic_ns(), label, 'transfer-released'))
            except (BrokenPipeError, ConnectionResetError):
                events.append((time.monotonic_ns(), label, 'connection-closed'))
            finally:
                active.discard(label)

    server = None
    server_serving = False
    server_restore_failure = None
    try:
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        # SIGINT must see either the refused start or an owned running server.
        previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
        try:
            thread.start()
            server_serving = True
        except BaseException:
            try:
                signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
            except BaseException as secondary:
                # A pending SIGINT delivered during restoration cannot replace the start refusal.
                server_restore_failure = secondary
            raise
        else:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
        base = f'http://127.0.0.1:{server.server_port}'
        record_fixture_environment(root, evidence)
        for name in ('home', 'config', 'state', 'data', 'cache', 'runtime', 'bin', 'output 100% $ é'):
            (root / name).mkdir(mode=0o700)
        output = root / 'output 100% $ é'
        external = output / 'outside-witness.txt'
        external.write_text('untouched external witness')
        original = external.stat()
        real_ytdlp = os.environ.get('YTDLP_REAL_BINARY') or shutil.which('yt-dlp')
        require(real_ytdlp, 'yt-dlp is required')
        real_deno = shutil.which('deno')
        require(real_deno, 'Deno is required')
        # Prefer the already installed standalone runtime when available; do not
        # download, update or execute personal configuration in this qualification.
        installed = Path.home() / '.local/share/yt-dlp-aria2-downloader/runtime/yt-dlp/current/yt-dlp_linux'
        if not os.environ.get('YTDLP_REAL_BINARY') and installed.is_file():
            real_ytdlp = str(installed.resolve())
        version = subprocess.check_output([real_ytdlp, '--ignore-config', '--no-plugin-dirs', '--version'], text=True).strip()
        deno_version = subprocess.check_output([real_deno, '--version'], text=True).split()[1]
        with Path(real_ytdlp).open('rb') as binary:
            kind = 'ELF' if binary.read(4) == b'\x7fELF' else 'script-or-other'
        (root / 'fixture-tools.log').write_text(json.dumps(dict(
            process_scope='authenticated-consumers', yt_dlp_version=version, yt_dlp_kind=kind, deno_version=deno_version)) + '\n')
        (root / 'fixture-tools.log').chmod(0o600)
        runtime = root / 'data/yt-dlp-aria2-downloader/runtime'
        yt_dir = runtime / 'yt-dlp' / version
        deno_dir = runtime / 'deno' / deno_version
        yt_dir.mkdir(parents=True, mode=0o700)
        deno_dir.mkdir(parents=True, mode=0o700)
        shutil.copy2(real_deno, deno_dir / 'deno')
        (yt_dir.parent / 'current').symlink_to(version)
        (deno_dir.parent / 'current').symlink_to(deno_version)
        shim = yt_dir / 'yt-dlp_linux'
        shim.write_text('''#!/usr/bin/python3
import os, subprocess, sys, time
from pathlib import Path
args = sys.argv[1:]
real = os.environ['FIXTURE_REAL_YTDLP']
if '--batch-file' in args:
    index = args.index('--batch-file'); del args[index:index+2]
    args += ['--load-info-json', os.environ['FIXTURE_SEED']]
if '--dump-single-json' in args and os.environ.get('FIXTURE_PLAN_GATE'):
    result = subprocess.run([real, *args], stdout=subprocess.PIPE)
    Path(os.environ['FIXTURE_PLAN_GATE'] + '.ready').write_text('ready')
    while not Path(os.environ['FIXTURE_PLAN_GATE']).exists(): time.sleep(.01)
    sys.stdout.buffer.write(result.stdout)
    sys.exit(result.returncode)
os.execv(real, [real, *args])
''')
        shim.chmod(0o700)
        zenity = root / 'bin/zenity'
        write_scripted_zenity(zenity)
        if os.environ.get('YTDLP_QUALIFY_ZENITY_EVENTS') == '1':
            event_path = PROJECT / 'tests/zenity-x11-events.py'
            event_spec = importlib.util.spec_from_file_location('zenity_events', event_path)
            event_module = importlib.util.module_from_spec(event_spec)
            event_spec.loader.exec_module(event_module)
            dialogs = event_module.Session(root)
            zenity.write_text('#!/usr/bin/python3\nimport os, sys\n'
                              f'os.execv(sys.executable, [sys.executable, "-I", "-B", {str(event_path)!r}, *sys.argv[1:]])\n')
        ffmpeg = root / 'bin/ffmpeg'
        ffmpeg.write_text('''#!/usr/bin/python3
import os, sys
from pathlib import Path
args = sys.argv[1:]
if os.environ.get('FIXTURE_SLOW_REMUX') and '-i' in args and any(a.endswith('.mkv') for a in args):
    Path(os.environ['FIXTURE_SLOW_REMUX']).write_text(str(os.getpid()))
    args.insert(args.index('-i'), '-re')
os.execv(os.environ['FIXTURE_REAL_FFMPEG'], [os.environ['FIXTURE_REAL_FFMPEG'], *args])
''')
        ffmpeg.chmod(0o700)
        shared = dict(os.environ, HOME=str(root / 'home'), XDG_CONFIG_HOME=str(root / 'config'),
                      XDG_STATE_HOME=str(root / 'state'), XDG_DATA_HOME=str(root / 'data'),
                      XDG_CACHE_HOME=str(root / 'cache'), XDG_RUNTIME_DIR=str(root / 'runtime'),
                      PATH=str(root / 'bin') + os.pathsep + os.environ['PATH'],
                      YTDLP_ARIA2_MANAGED_RUNTIME_UPDATE='0', YTDLP_DISABLE_REMOTE_EJS='1',
                      FIXTURE_REAL_YTDLP=real_ytdlp, FIXTURE_REAL_FFMPEG=shutil.which('ffmpeg'),
                      FIXTURE_OUTPUT=str(output), FIXTURE_DIALOG_LOG_DIR=str(root))
        if dialogs is not None:
            shared.update(dialogs.env)
        for key in ('YTDLP_ARIA2_YTDLP_BIN', 'YTDLP_ARIA2_DENO_BIN', 'YTDLP_ARIA2_SUPERVISED_SESSION',
                    'YTDLP_ARIA2_SKIP_RUNTIME_UPDATE'):
            shared.pop(key, None)
        lock_roots = [Path(line) for line in subprocess.check_output(
            ['python3', str(PROJECT / 'src/private-aria2-plan.py'), 'coordination-roots'],
            env=shared, text=True).splitlines()]
        require(lock_roots, 'no historical coordination roots were qualified')
        info = output.stat()
        buckets = [root / ('resources-' + hashlib.sha256(str((info.st_dev, info.st_ino)).encode()).hexdigest())
                   for root in lock_roots]
        # A new directory may reuse an old inode. Retained records from earlier
        # incarnations must remain intact, not count as activity of this fixture.
        initial_records = {}
        for bucket in buckets:
            for path in bucket.glob('*.resume.json'):
                payload = path.read_bytes()
                initial_records[path] = (hashlib.sha256(payload).hexdigest(), json.loads(payload)['active'])

        for index, color in enumerate(('red', 'green', 'blue', 'yellow')):
            path = root / f'source-{index}.mp4'
            subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'lavfi', '-i',
                            f'color=c={color}:s={FIXTURE_FRAME_WIDTH}x{FIXTURE_FRAME_HEIGHT}:r=10,noise=alls=20:allf=t+u:all_seed={index + 1}', '-f', 'lavfi', '-i',
                            f'sine=frequency={440 + index * 220}', '-t', '4', '-c:v', 'libx264',
                            '-preset', 'ultrafast', '-crf', '0', '-c:a', 'aac', '-movflags', '+faststart', str(path)], check=True)
        expected = [decoded_hash(root / f'source-{i}.mp4') for i in range(4)]
        require(len(set(expected)) == 4, 'source content witnesses are not distinct')

        def launch(label, index=0, *, gui=False, title=None, ident=None, native=False, slow=False,
                   plan_gate=False, destination=None, request_label=None, mode='video', alternate_runtime=False,
                   engine=None):
            nonlocal launch_log_failure
            media[label] = root / f'source-{index}.mp4'
            gates.setdefault(label, threading.Event())
            seed = root / f'{label}.json'
            seed.write_text(json.dumps({'id': ident or label, 'title': title or label,
                'extractor': 'generic', 'extractor_key': 'Generic', 'webpage_url': base + '/request/' + label,
                'duration': 4, 'formats': [{'format_id': 'av', 'url': base + '/' + label + '.mp4',
                'ext': 'mp4', 'protocol': 'http', 'vcodec': 'h264', 'acodec': 'aac',
                'http_headers': {'X-Native-Fixture': '1'} if native else {}}]}))
            seed.chmod(0o600)
            token = os.urandom(24).hex()
            env = dict(shared, FIXTURE_SEED=str(seed), FIXTURE_URL=base + '/request/' + (request_label or label),
                       YTDLP_QUALIFICATION_TOKEN=token, FIXTURE_LABEL=label)
            if slow:
                env['FIXTURE_SLOW_REMUX'] = str(root / f'{label}.remux')
            if plan_gate:
                env['FIXTURE_PLAN_GATE'] = str(root / f'{label}.plan-gate')
            if alternate_runtime:
                alternate = root / 'alternate-runtime'
                alternate.mkdir(mode=0o700, exist_ok=True)
                env['XDG_RUNTIME_DIR'] = str(alternate)
            result = root / f'{label}.result'
            args = ['bash', str(engine or PROJECT / 'src' / ('download-video-gui.sh' if gui else 'download-video.sh'))]
            if not gui:
                url_file = root / f'{label}.url'
                url_file.write_text(env['FIXTURE_URL'] + '\n')
                url_file.chmod(0o600)
                args += ['--url-file', str(url_file), '--output-dir', str(destination or output),
                         '--result-file', str(result), '--mode', mode]
            obs = observer_module.Observer(token)
            log = (root / f'{label}.log').open('wb')
            try:
                process = subprocess.Popen(args, env=env, stdout=log, stderr=subprocess.STDOUT)
                entry = (label, process, obs, index)
                processes.append(entry)
                obs.child(process)
            except BaseException as first:
                try:
                    log.close()
                except OSError as close_error:
                    launch_log_failure = (label, close_error)
                    raise first from close_error
                raise
            log.close()
            expected_final[process.pid] = output / f'{title or label} [{ident or label}].mkv'
            events.append((time.monotonic_ns(), label, 'launched'))
            return entry

        def finish(entry, expected_status=0, *, check_media=True):
            label, process, obs, index = entry
            wait_until(lambda: process.poll() is not None, f'{label} did not terminate', 30)
            events.append((time.monotonic_ns(), label, 'parent-exited'))
            state = terminal_observation(obs.sample())
            (root / f'{label}.before-rescue.json').write_text(json.dumps(state))
            require(process.returncode == expected_status,
                    f'{label} status {process.returncode}, expected {expected_status}; see {root / (label + ".log")}')
            require(not state['live'], f'{label} left live descendants before rescue')
            require(not state['url_in_argv'], f'{label} exposed synthetic URL in process arguments')
            events.append((time.monotonic_ns(), label, 'consumers-observed-quiescent'))
            if expected_status == 0 and check_media:
                final = expected_final[process.pid]
                require(final.is_file(), f'{label} did not publish directly in the selected directory')
                require(decoded_hash(final) == expected[index], f'{label} produced the wrong media content')

        def wait_active(entry):
            label, p, obs, _ = entry
            wait_until(lambda: label in active or p.poll() is not None, f'{label} never reached transfer barrier')
            require(p.poll() is None,
                    f'{label} exited before transfer (status {p.returncode}); '
                    f'see {evidence / (label + ".log")} and {evidence / (label + ".dialogs.log")}')
            terminal_observation(obs.sample())

        if dialogs is not None:
            completed_gui = set()
            for label in ('entry-window-close', 'entry-cancel'):
                finish(launch(label, gui=True), check_media=False)
                completed_gui.add(label)
                outcomes = [json.loads(line) for line in (root / 'dialog-events.jsonl').read_text().splitlines()]
                validate_native_dialogs(outcomes, completed_gui)

        # GUI/GUI and GUI/CLI share every HOME/XDG/runtime root, plus destination.
        for cycle, modes in enumerate(((True, True, True), (True, False, True), (False, False, False))):
            a, b, c = [launch(f'cycle{cycle}-{letter}', i, gui=modes[i], slow=cycle == 1 and i == 0,
                              native=cycle == 2 and i == 0)
                       for i, letter in enumerate('ABC')]
            for item in (a, b, c):
                wait_active(item)
            require(all(item[0] in active for item in (a, b, c)), 'transfers did not overlap')
            if cycle == 2:
                wait_until(lambda: any(p.stat().st_size for p in output.glob(a[0] + '*.part')),
                           'native transfer did not flush its owned partial before cancellation')
            if cycle == 1:
                gates[a[0]].set()
                wait_until(lambda: (root / f'{a[0]}.remux').exists(), 'real remux was not reached')
                ffpid = int((root / f'{a[0]}.remux').read_text())
                wait_until(lambda: Path(f'/proc/{ffpid}/comm').read_text().strip() == 'ffmpeg', 'FFmpeg did not exec')
            events.append((time.monotonic_ns(), a[0], 'closure-request'))
            if dialogs is not None and cycle < 2:
                request_progress_closure(dialogs, a[0])
                finish(a, 130)
            else:
                a[1].send_signal(signal.SIGTERM)
                finish(a, 143)
            require(b[1].poll() is None and c[1].poll() is None, 'closing A interrupted B/C')
            d = launch(f'cycle{cycle}-D', 3, gui=False)
            wait_active(d)
            for item in (b, c, d):
                gates[item[0]].set()
            for item in (b, c, d):
                finish(item)
            gates[a[0]].set()
            if cycle == 2:
                partials = list(output.glob(a[0] + '*.part'))
                require(partials and any(p.stat().st_size for p in partials), 'native cancellation left no resume witness')
                resumed = launch('native-resumed', 0, title=a[0], ident=a[0], request_label=a[0], native=True)
                wait_active(resumed)
                gates[resumed[0]].set()
                finish(resumed)

        if dialogs is not None:
            restarted = launch('new-download', gui=True)
            wait_active(restarted)
            gates[restarted[0]].set()
            finish(restarted)
            dialog_events = [json.loads(line) for line in (root / 'dialog-events.jsonl').read_text().splitlines()]
            validate_native_dialogs(dialog_events, set(NATIVE_DIALOG_ACTIONS) - {'stopping-owner'})
            require((root / 'new-download.new-download').is_file(),
                    'real completion dialog did not restart the GUI')

        # Distinct URLs with identical reserved filenames conflict in two CLIs;
        # a path alias and a different XDG_RUNTIME_DIR still use the same inode.
        first = launch('conflict-owner', title='same target', ident='same')
        wait_active(first)
        alias = root / 'destination-alias'
        alias.symlink_to(output, target_is_directory=True)
        contender = launch('conflict-other-url', title='same target', ident='same', destination=alias, alternate_runtime=True)
        finish(contender, 75)
        # Video plans MKV and audio plans the native input name, but both would
        # modify the same MP4. Distinct final names must not bypass exclusion.
        audio_conflict = launch('conflict-other-profile', title='same target', ident='same', mode='audio')
        finish(audio_conflict, 75)
        require(first[1].poll() is None, 'conflict touched the reservation owner')
        first[1].send_signal(signal.SIGTERM)
        finish(first, 143)
        gates[first[0]].set()
        # A later independent CLI is admitted after completed cleanup.
        again = launch('after-conflict', 2)
        wait_active(again)
        gates[again[0]].set()
        finish(again)

        # Keep a real aria2 consumer stopped with an open staging FD while the
        # GUI starts closing. The competitor is planned before the signal so
        # its reservation probe runs inside the ordinary escalation deadline.
        owner = launch('stopping-owner', gui=True, title='stop owner', ident='stop')
        independent = launch('stopping-independent', 1)
        wait_active(owner)
        wait_active(independent)
        contender = launch('stopping-contender', title='stop owner', ident='stop', plan_gate=True)
        gate = root / 'stopping-contender.plan-gate'
        wait_until(lambda: gate.with_suffix('.plan-gate.ready').exists(), 'conflict plan did not reach barrier')
        live = terminal_observation(owner[2].sample())['live']
        consumers = []
        for candidate, row in live.items():
            try:
                command = Path(f'/proc/{candidate}/comm').read_text().strip()
            except FileNotFoundError:
                # Short-lived siblings can exit after the observer snapshot.
                # The actual barrier consumer must still be found uniquely.
                continue
            if command == 'aria2c':
                consumers.append((int(candidate), row))
        require(len(consumers) == 1, 'real aria2 consumer was not observed')
        pid, identity = consumers[0]
        staging = [Path(os.readlink(fd)).parent for fd in Path(f'/proc/{pid}/fd').iterdir()
                   if '/.yt-dlp-aria2.' in os.readlink(fd) and os.readlink(fd).endswith('.download')]
        require(staging, 'aria2 did not retain an open staging media descriptor')
        consumer_handle = os.pidfd_open(pid)
        try:
            require((observer_module.current_process(pid) or {}).get('start') == identity['start'],
                    'aria2 identity changed before the cancellation barrier')
            signal.pidfd_send_signal(consumer_handle, signal.SIGSTOP)
        finally:
            os.close(consumer_handle)
        wait_until(lambda: (observer_module.current_process(pid) or {}).get('state') == 'T', 'aria2 did not stop at barrier')
        events.append((time.monotonic_ns(), owner[0], 'consumer-stopped-with-open-fd'))
        owner[1].send_signal(signal.SIGTERM)
        events.append((time.monotonic_ns(), owner[0], 'closure-request'))
        gate.touch()
        finish(contender, 75)
        require((observer_module.current_process(pid) or {}).get('start') == identity['start'], 'consumer escaped the cancellation barrier')
        require(all(path.is_dir() for path in staging), 'staging removed while real aria2 still holds its media FD')
        require(owner[1].poll() is None, 'GUI reported closure with a stopped live consumer')
        require(independent[1].poll() is None, 'independent request was interrupted')
        events.append((time.monotonic_ns(), owner[0], 'reservation-refused-before-last-access'))
        consumer_handle = os.pidfd_open(pid)
        try:
            require((observer_module.current_process(pid) or {}).get('start') == identity['start'],
                    'aria2 identity changed before releasing the cancellation barrier')
            signal.pidfd_send_signal(consumer_handle, signal.SIGCONT)
        finally:
            os.close(consumer_handle)
        finish(owner, 143)
        require(all(not path.exists() for path in staging), 'confirmed aria2 shutdown retained active staging')
        events.append((time.monotonic_ns(), owner[0], 'staging-cleaned'))
        gates[owner[0]].set()
        fresh = launch('stopping-relaunch', title='stop owner', ident='stop')
        wait_active(fresh)
        gates[fresh[0]].set()
        gates[independent[0]].set()
        finish(fresh)
        finish(independent)

        # Exact historical inode, both launch orders. No old executable is
        # patched or credited with the new supervisor's guarantees.
        legacy_key = hashlib.sha256((str(output.resolve()) + '\0').encode()).hexdigest()
        for index, lock_root in enumerate(lock_roots):
            with (lock_root / (legacy_key + '.lock')).open('a') as legacy:
                fcntl.flock(legacy, fcntl.LOCK_EX | fcntl.LOCK_NB)
                rejected = launch(f'old-before-new-{index}', 1)
                finish(rejected, 75)
        new = launch('new-before-old', 3)
        wait_active(new)
        for lock_root in lock_roots:
            with (lock_root / (legacy_key + '.lock')).open('a') as legacy:
                try:
                    fcntl.flock(legacy, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    raise AssertionError('old exclusive protocol bypassed a new active writer')
        gates[new[0]].set()
        finish(new)
        if os.environ.get('YTDLP_LEGACY_ENGINE'):
            legacy_engine = Path(os.environ['YTDLP_LEGACY_ENGINE']).resolve(strict=True)
            old = launch('legacy-real-first', 0, engine=legacy_engine)
            wait_active(old)
            blocked = launch('new-behind-legacy-real', 1)
            finish(blocked, 75)
            gates[old[0]].set()
            finish(old)
            current = launch('current-before-legacy-real', 2)
            wait_active(current)
            blocked = launch('legacy-real-behind-current', 3, engine=legacy_engine)
            finish(blocked, 75)
            gates[current[0]].set()
            finish(current)
        truncated = launch('truncated-owner', title='é' * 90 + 'one', ident='long')
        wait_active(truncated)
        equivalent = launch('truncated-other', title='é' * 90 + 'two', ident='long')
        finish(equivalent, 75)
        truncated[1].send_signal(signal.SIGTERM)
        finish(truncated, 143)
        gates[truncated[0]].set()
        changed_records = []
        final_digests = {}
        for bucket in buckets:
            root_records = []
            for path in bucket.glob('*.resume.json'):
                payload = path.read_bytes()
                digest = hashlib.sha256(payload).hexdigest()
                final_digests[path] = digest
                if initial_records.get(path, (None, False))[0] != digest:
                    root_records.append(json.loads(payload))
            require(root_records and all(not row['active'] for row in root_records),
                    'completed cycles left an active or missing coordination checkpoint')
            changed_records.extend(root_records)
        require(all(final_digests.get(name) == digest for name, (digest, active) in initial_records.items() if active),
                'fixture changed or removed an older active checkpoint')
        require(not any(event[2] == 'barrier-timeout' for event in events), 'a transfer barrier expired')
        require(external.read_text() == 'untouched external witness', 'external witness changed')
        current = external.stat()
        require((original.st_dev, original.st_ino, original.st_mtime_ns, original.st_ctime_ns) ==
                (current.st_dev, current.st_ino, current.st_mtime_ns, current.st_ctime_ns), 'external identity changed')
        if dialogs is not None:
            outcomes = [json.loads(line) for line in (root / 'dialog-events.jsonl').read_text().splitlines()]
            validate_native_dialogs(outcomes, set(NATIVE_DIALOG_ACTIONS))
        else:
            for label, *_ in processes:
                trace = root / (label + '.dialogs.log')
                if trace.exists():
                    outcomes = [json.loads(line) for line in trace.read_text().splitlines()]
                    require(not any(row['dialog_error'] or row['event'] == 'fixture-adapter-failed'
                                    for row in outcomes), f'{label} displayed an unexpected fixture error')
        succeeded = True
    except BaseException as error:
        qualification_failure(failures, 'scenario', error=error)
        if server_restore_failure is not None:
            qualification_failure(failures, 'server-start-unmask', error=server_restore_failure)
        if launch_log_failure is not None:
            qualification_failure(failures, 'launch-log-close', *launch_log_failure)
    finally:
        # An earlier error and every adverse terminal result survive successful rescue.
        # Fixtures are always retained; uncertain consumers never authorize deletion.
        finalize_fixture(root, evidence, processes, gates, server, dialogs, events, failures,
                         server_serving=server_serving)
    if succeeded and not failures:
        print('PASS: real shared-destination GUI/GUI, GUI/CLI, CLI conflicts, transfer/remux cancellation, D relaunch and decoded contents.', flush=True)
        print('Qualification passed.', flush=True)
        return 0
    print('Qualification FAILED; evidence preserved.', flush=True)
    return 1


if __name__ == '__main__':
    if len(sys.argv) == 1:
        sys.exit(main())
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--stage-evidence', nargs=2, type=Path, required=True, metavar=('SOURCE', 'OUTPUT'))
    parser.add_argument('--current-stable', action='store_true')
    parser.add_argument('--partial', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    try:
        stage_evidence(*args.stage_evidence, partial=args.partial, current_stable=args.current_stable)
    except (OSError, ValueError, AssertionError, KeyError, TypeError, RecursionError, OverflowError):
        # Parser/library errors can echo candidate-controlled text or paths.
        print('Shared-destination public evidence validation failed.', file=sys.stderr)
        sys.exit(65)
