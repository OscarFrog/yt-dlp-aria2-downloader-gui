# SPDX-License-Identifier: MIT
"""yt-dlp-aria2-downloader-gui: tests/coordination-integration.py.

Exercise cross-registry reservation compatibility, admission and cleanup with
real Bash actors, flock descriptors and deterministic checkpoint barriers.
"""

import errno
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import selectors
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack, nullcontext, redirect_stderr
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import mock


PROJECT = Path(__file__).resolve().parents[1] / 'src'
HELPER = PROJECT / 'private-aria2-plan.py'

# Relocate the two historical parents and inject named filesystem faults
# or a signal to the publishing helper alone after a real component move.
# Production candidate selection, validation, lock acquisition and checkpoints
# remain intact. A healthy runtime root keeps metadata out of the fault's scope.
HELPER_SHIM = '''import errno, importlib.util, json, os, sys
from pathlib import Path
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location('production', os.environ['COORDINATION_HELPER'])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
root = Path(os.environ['COORDINATION_FIXTURE'])
if os.environ.get('COORDINATION_TRACE_NATIVE') == '1' and sys.argv[1:2] == ['check-native-final']:
    with (root / 'native-probes').open('ab') as probes:
        probes.write(b'native\\n')
real_candidates = m.private_root_candidates
def candidates(*, disk, no_runtime):
    mapping = {'/tmp': root / 'primary', '/var/tmp': root / 'fallback'}
    if os.environ.get('COORDINATION_READ_CASE') == 'alias':
        mapping['/var/tmp'] = mapping['/tmp']
    return [(mapping.get(str(path), path), runtime)
            for path, runtime in real_candidates(disk=disk, no_runtime=no_runtime)]
m.private_root_candidates = candidates
real_write = m.os.write
def write(descriptor, data):
    target = Path(os.readlink(f'/proc/self/fd/{descriptor}'))
    if descriptor == 1 and target == Path('/dev/full') and sys.argv[1] == 'resource-plan':
        state = Path(sys.argv[sys.argv.index('--state') + 1])
        if state.is_file() and state.with_name('transfer-plan.json').is_file():
            print('INJECTED_RESERVATION_OUTPUT', file=sys.stderr, flush=True)
    failing = os.environ.get('COORDINATION_PROBE_FAILURE', '')
    if (failing and target.name.startswith('.probe-')
            and target.is_relative_to(root / failing)):
        print('INJECTED_PROBE_ENOSPC', file=sys.stderr, flush=True)
        raise OSError(errno.ENOSPC, 'fixture private-root probe is full')
    return real_write(descriptor, data)
m.os.write = write
if os.environ.get('COORDINATION_SHARE_TERM') in ('present', 'moved') and sys.argv[1:2] == ['share-media']:
    import signal
    def interrupt_share(fd, mode):
        source = root / 'output' / (os.environ['COORDINATION_SHARE_TERM'] + '.opus')
        if not os.path.samestat(os.fstat(fd), source.stat()) or mode & 0o444 != 0o444:
            raise AssertionError('unexpected sharing target')
        if os.environ['COORDINATION_SHARE_TERM'] == 'moved':
            source.rename(root / 'held')
        print('INJECTED_SHARE_TERM', file=sys.stderr, flush=True)
        signal.raise_signal(signal.SIGTERM)
        raise AssertionError('sharing continued after TERM')
    m.os.fchmod = interrupt_share
if os.environ.get('COORDINATION_COMMIT_SIGNAL') and sys.argv[1:2] == ['commit']:
    import signal
    real_publish = m.publish_without_overwrite
    def interrupt_publish(source, destination, moved):
        identity = real_publish(source, destination, moved)
        if destination.read_bytes() != b'component' or source.exists():
            raise AssertionError('component move not observed')
        number = int(os.environ['COORDINATION_COMMIT_SIGNAL'])
        signal.raise_signal(number)
        print(f'HELPER_SIGNAL={number}', file=sys.stderr, flush=True)
        return identity
    m.publish_without_overwrite = interrupt_publish
if os.environ.get('COORDINATION_LATE_CLOSE') and sys.argv[1:2] == ['resource-plan']:
    import fcntl
    real_close = os.close
    def close(fd):
        held = fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_PATH
        target = Path(os.readlink(f'/proc/self/fd/{fd}')).name if held else ''
        real_close(fd)
        if target == os.environ['COORDINATION_LATE_CLOSE']:
            print('INJECTED_PIN_CLOSE', file=sys.stderr, flush=True)
            raise OSError(errno.EIO, 'late close')
    m.os.close = close
real_replace = m.replace_private_json
activated = 0
def replace(path, payload):
    global activated
    if sys.argv[1] == 'check-native-final' and os.environ.get('COORDINATION_REVOKE') == 'fail':
        assert payload['binding'] is None and payload['legacy_binding'] is None
        print('INJECTED_REVOCATION_FAILURE', file=sys.stderr, flush=True)
        if os.environ.get('COORDINATION_NEW_PART') == '1':
            partial = root / 'output' / (os.environ['COORDINATION_NAME'] + '.part')
            with partial.open('xb') as stream:
                stream.write(b'other writer')
        raise OSError(errno.EIO, 'fixture revocation failed')
    checkpoint = str(path).endswith('.resume.json')
    saving = checkpoint and '--action' in sys.argv and sys.argv[sys.argv.index('--action') + 1] == 'save'
    if saving and os.environ.get('COORDINATION_SAVE_FAILURE'):
        with (root / 'save-attempts.jsonl').open('a') as log:
            log.write(json.dumps(str(path)) + '\\n')
        if path.is_relative_to(root / os.environ['COORDINATION_SAVE_FAILURE']):
            raise OSError(errno.EIO, 'fixture checkpoint write failed', str(path))
    result = real_replace(path, payload)
    if checkpoint and payload.get('active') is True:
        activated += 1
        if activated == 1 and os.environ.get('COORDINATION_ACTIVATION_BARRIER') == '1':
            print(f'ACTIVATED|{os.getpid()}', flush=True)
            assert sys.stdin.readline().strip() == 'release'
    return result
m.replace_private_json = replace
raise SystemExit(m.main())
'''

ACTOR = '''#!/usr/bin/env bash
source "${COORDINATION_FIXTURE}/engine-functions.sh"
PRIVATE_ARIA2_HELPER="${COORDINATION_FIXTURE}/helper.py"
OUTPUT_DIR=${COORDINATION_OUTPUT}
MODE=video
MACHINE_PROGRESS=false
YOUTUBE_HLS_FIREFOX=false
RESULT_FILE=''
URL='https://example.invalid/coordination-fixture'
YT_DLP_OPTIONS=()
trap cleanup EXIT
trap 'request_shutdown TERM 143' TERM
if [[ -n ${COORDINATION_STAT_FAILURE:-} ]]; then
    # Refuse only the identity stat for the selected lock and observation view.
    # All output-directory and private-storage observations remain real.
    stat() {
        local target='' kind='' view=''
        if [[ $# == 4 && $2 == '%d:%i:%u' && $3 == -- ]]; then
            target=$4
            case $1 in
                -Lc) view=opened; target=$(readlink -- "${target}") || return $? ;;
                -c) view=visible ;;
            esac
            if [[ ${target##*/} == resource-*.lock ]]; then
                kind=fine
            elif [[ ${target##*/} =~ ^[[:xdigit:]]{64}\\.lock$ ]]; then
                kind=historical
            fi
            if [[ -n ${kind} && ${COORDINATION_STAT_FAILURE} == "${kind}-${view}" ]]; then
                printf 'INJECTED_LOCK_STAT_FAILURE|%s|%s\\n' "${COORDINATION_STAT_FAILURE}" "${LC_ALL:-unset}" >&2
                return 1
            fi
        fi
        command stat "$@"
    }
fi
if [[ ${COORDINATION_OLD_RESOLVER:-0} == 1 ]]; then
    # Model the previous one-registry protocol through its real allocator.
    # The actual production lock/admission/cleanup bodies are not replaced.
    resolve_coordination_roots() {
        resolve_lock_root RESOURCE_LOCK_ROOT false || return $?
        RESOURCE_LOCK_ROOTS=("${RESOURCE_LOCK_ROOT}")
        RESOURCE_REGISTRY_OPTIONS=()
    }
fi
prepare_output_directory
prepare_private_work_files
python3 -B - "${PRIVATE_ARIA2_PLAN}" "${OUTPUT_DIR}" "${COORDINATION_NAME}" <<'PY_PLAN'
import json, sys
from pathlib import Path
target, output, name = sys.argv[1:]
Path(target).write_text(json.dumps({'id': 'fixture-media', 'extractor_key': 'Generic',
    'requested_downloads': [{'filename': str(Path(output) / name), 'format_id': 'av',
    'ext': 'mp4', 'protocol': 'http', 'url': 'https://example.invalid/synthetic'}]}))
PY_PLAN
acquire_resource_reservations
if [[ ${COORDINATION_REVOKE:-} == last ]]; then
    export COORDINATION_REVOKE=fail
    PRIVATE_TRANSPORT=native
    run_final_ytdlp_transfer() { exit 88; }
    execute_selected_transport
    exit 89
fi
# Cross the real transfer boundary before the fixture can create partials.
YTDLP_BIN=fixture PRIVATE_TRANSPORT=native
run_supervised_ytdlp() {
    printf 'ADMITTED|%s\\n' "${RESOURCE_STATE_FILE}"
    IFS= read -r action
    [[ ${action} == exit ]]
}
run_final_ytdlp_transfer
'''


def load_plan_module(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, HELPER)
    assert spec is not None and spec.loader is not None
    plan = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plan)
    return plan


def gui_dialog_functions():
    """Load the dialog dependencies when an actor skips the GUI entry point."""
    source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
    entrypoint = 'main "$@"\n'
    if not source.endswith(entrypoint):
        raise AssertionError('GUI entry point changed')
    return source.removesuffix(entrypoint) + (PROJECT / 'private-process-signals.sh').read_text(encoding='utf-8')


class DiagnosticStatusTests(unittest.TestCase):
    def test_engine_requires_requested_text(self):
        engine = str(PROJECT / 'download-video.sh')
        for option, marker in (('--help', b'Usage:'), ('--version', b'download-video.sh version ')):
            with self.subTest(option=option), open('/dev/full', 'wb', buffering=0) as full:
                normal = subprocess.run([engine, option], capture_output=True, timeout=5)
                self.assertEqual((normal.returncode, normal.stderr), (0, b''))
                self.assertTrue(normal.stdout.startswith(marker) and normal.stdout.endswith(b'\n'))
                failed = subprocess.run([engine, option], stdout=full, stderr=subprocess.PIPE, timeout=5)
                closed = subprocess.run(['bash', '-c', 'exec "$@" >&-', 'closed', engine, option],
                                        capture_output=True, timeout=5)
                self.assertEqual(closed.stdout, b'')
                for result in (failed, closed):
                    self.assertEqual(result.returncode, 1)
                    self.assertNotIn(marker, result.stderr)

    def test_completion_notice_preserves_published_result(self):
        source = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
trap cleanup EXIT
trap 'request_shutdown TERM 143' TERM
trap ':' CONT
trap -p PIPE >before
YOUTUBE_HLS_FIREFOX=false ARTE_ENABLED=false MACHINE_PROGRESS=$1 DOWNLOAD_STATUS=0
DOWNLOAD_READY_FILE=$PWD/ready
normalize_successful_path_record() { :; }
validate_and_publish_result() {
    printf 'completed\n' >media
    printf '%s\n' "$PWD/media" >receipt
    printf 'ready\n' >"$DOWNLOAD_READY_FILE"
}
if [[ $2 == interrupted ]]; then
    # Signal the engine alone at the ordinary write. If it is waiting
    # for another writer, that writer will run past this barrier.
    printf() {
        if [[ $'\nDownload completed successfully.' == ${2-} ]]; then
            builtin kill -s TERM "$$" || exit 81
            : >continued
        fi
        builtin printf "$@"
    }
fi
finalize_download
trap -p PIPE >after
trap -p CONT >resume
'''
        notice = b'\nDownload completed successfully.\n'
        with ExitStack() as stack:
            full = stack.enter_context(open('/dev/full', 'wb', buffering=0))
            reader, writer = os.pipe()
            stack.callback(os.close, writer)
            os.close(reader)
            for machine in ('false', 'true'):
                sinks = [('normal', subprocess.PIPE), ('full', full), ('broken-pipe', writer)]
                if machine == 'false':
                    sinks.append(('interrupted', subprocess.PIPE))
                for sink, target in sinks:
                    with self.subTest(machine=machine, sink=sink), tempfile.TemporaryDirectory() as work:
                        root = Path(work).resolve()
                        stdout, stderr = (target, subprocess.PIPE) if machine == 'false' else (subprocess.PIPE, target)
                        result = subprocess.run(['bash', '-s', '--', machine, sink], cwd=root, input=actor.encode(),
                                                stdout=stdout, stderr=stderr, timeout=5)
                        if sink == 'interrupted':
                            self.assertEqual((result.returncode, result.stdout), (143, b''))
                            self.assertFalse((root / 'continued').exists())
                        else:
                            self.assertEqual(result.returncode, 0)
                            self.assertEqual((root / 'before').read_bytes(), (root / 'after').read_bytes())
                            self.assertEqual(bool((root / 'resume').read_bytes()), machine == 'true')
                        if machine == 'false':
                            self.assertEqual(result.stderr, b'')
                        if sink == 'normal':
                            self.assertEqual((result.stdout, result.stderr),
                                             (notice, b'') if machine == 'false' else (b'', notice))
                        elif machine == 'true':
                            self.assertEqual(result.stdout, b'')
                        self.assertEqual((root / 'media').read_bytes(), b'completed\n')
                        self.assertEqual((root / 'receipt').read_bytes(), os.fsencode(root / 'media') + b'\n')
                        self.assertFalse((root / 'ready').exists())

    def test_plan_help_requires_delivery_to_stdout(self):
        def run(*args, output=subprocess.PIPE, unbuffered=False, closed=False):
            command = [sys.executable, '-IBu' if unbuffered else '-IB', str(HELPER), *args]
            if closed:
                command = ['bash', '-c', 'exec "$@" >&-', 'closed-stdout', *command]
            return subprocess.run(command, stdin=subprocess.DEVNULL, stdout=output,
                                  stderr=subprocess.PIPE, timeout=10, check=False)

        for prefix, marker in (((), b'coordination-roots'), (('classify',), b'--allow-https-direct')):
            args = (*prefix, '--help')
            with self.subTest(command=prefix):
                normal = run(*args)
                self.assertEqual((normal.returncode, normal.stderr), (0, b''))
                self.assertIn(marker, normal.stdout)
                self.assertTrue(normal.stdout.endswith(b'\n'))
                with open('/dev/full', 'wb', buffering=0) as full:
                    for unbuffered in (False, True):
                        result = run(*args, output=full, unbuffered=unbuffered)
                        self.assertEqual(result.returncode, 70, result.stderr)
                        self.assertIn(b'cannot write help', result.stderr)
                        self.assertNotIn(b'Exception ignored', result.stderr)
                closed = run(*args, closed=True)
                self.assertEqual((closed.returncode, closed.stdout), (70, b''))
                self.assertIn(b'cannot write help', closed.stderr)
                self.assertNotIn(marker, closed.stderr)
        usage = run('classify')
        self.assertEqual((usage.returncode, usage.stdout), (2, b''))
        self.assertIn(b'--plan', usage.stderr)

    def test_exit_ignores_late_signal_before_retirement(self):
        """Inject just after disarming EXIT, before the first cleanup action."""
        closing = r'''
trap() {
    builtin trap "$@" || exit 80
    if [[ $1 == - && $2 == EXIT ]]; then
        printf 'delivering %s\n' "$late"
        builtin kill -s "$late" "$BASHPID" || exit 81
        printf 'returned\n'
    fi
}
late=$1
case $2 in
    engine)
        DOWNLOAD_WORKER_PID=synthetic
        stop_download_worker() { printf 'retire worker\n'; }
        ;;
    gui)
        WORKER_PID=synthetic
        mkfifo -m 600 channel || exit 83
        exec {PROGRESS_CHANNEL_FD}<>channel || exit 83
        exec {reader}<channel || exit 83
        guard=$PROGRESS_CHANNEL_FD
        signal_gui_children() { [[ $1 == TERM ]] || exit 82; printf 'dialog signal\n'; }
        stop_worker() {
            local event='' observed=0
            [[ -z $PROGRESS_CHANNEL_FD && ! -e /proc/$BASHPID/fd/$guard ]] || exit 84
            IFS= read -r -t 1 -u "$reader" event || observed=$?
            [[ $observed == 1 && -z $event ]] || exit 85
            exec {reader}<&- || exit 86
            printf 'channel eof\n'
            printf 'retire worker\n'
        }
        retain_sanitized_log() { printf 'log\n'; }
        ;;
    runtime)
        remove_runtime_temporary() { printf 'remove %s\n' "$1"; }
        release_runtime_lock() { printf 'unlock\n'; }
        ;;
esac
exit 7
'''
        for name, role, retired in (
            ('download-video.sh', 'engine', b'retire worker\n'),
            ('download-video-gui.sh', 'gui', b'dialog signal\nchannel eof\nretire worker\nlog\n'),
            ('runtime-manager.sh', 'runtime', b'remove staged\nremove gpg\nremove work\nunlock\n'),
        ):
            source = (PROJECT / name).read_text(encoding='utf-8')
            self.assertTrue(source.endswith('main "$@"\n'))
            main = source[source.rindex('\nmain() {'):]
            traps = [line for line in main.splitlines() if line.startswith('    trap ')]
            self.assertTrue({'EXIT', 'HUP', 'INT', 'TERM'} <= {line.split()[-1] for line in traps})
            actor = source.removesuffix('main "$@"\n') + '\n'.join(traps) + '\n' + closing
            for late in ('HUP', 'INT', 'TERM'):
                with self.subTest(script=name, late=late), tempfile.TemporaryDirectory() as work:
                    result = subprocess.run(
                        ['bash', '-s', '--', late, role], input=actor.encode(), cwd=work, capture_output=True, timeout=4,
                    )
                    events = f'delivering {late}\nreturned\n'.encode('ascii') + retired
                    self.assertEqual((result.returncode, result.stdout, result.stderr), (7, events, b''))

    def test_setsid_search_error_is_not_a_missing_option(self):
        """Distinguish a missing option from failure of the help command or its search."""
        actor = r'''
fault=$1
setsid() {
    [[ $# == 1 && $1 == --help && $LC_ALL == C ]] || exit 81
    if [[ $fault == missing ]]; then
        printf '%s\n' '  -x, --extra   mentions --wait only in a description'
    else
        printf '%s\n' '  -w, --wait    wait for the command'
        # Valid output cannot establish support when the help command fails.
        [[ $fault != help ]] || return 1
    fi
}
grep() {
    if [[ $fault != search ]]; then command grep "$@"; return; fi
    command grep "$@" || exit 82
    return 2
}
if [[ $2 == gui ]]; then
    zenity() { exit 83; }
    initialize_zenity_command() { :; }
    resolve_script_dir() { printf -v "$1" '%s' "$PWD"; }
    python3() { [[ $4 == --check-capabilities ]] || exit 84; }
    resolve_runtime_tmpdir() { printf -v "$1" '%s' "$PWD"; }
    initialize_gui_paths() { :; }
    run_zenity_capture() { [[ $2 == --error ]] || exit 85; ZENITY_STATUS=1; }
    initialize_gui_environment
else
    check_setsid_capabilities
fi
exit 86
'''
        for name, role, status in (('download-video.sh', 'engine', 1), ('download-video-gui.sh', 'gui', 127)):
            source = (PROJECT / name).read_text(encoding='utf-8')
            self.assertTrue(source.endswith('main "$@"\n'))
            script = source.removesuffix('main "$@"\n') + actor
            for fault, message in (('missing', 'this version of setsid does not support --wait.'),
                                   ('search', 'unable to inspect setsid capabilities.'),
                                   ('help', 'unable to inspect setsid capabilities.')):
                with self.subTest(role=role, fault=fault), tempfile.TemporaryDirectory() as work:
                    if role == 'gui':
                        # Use the real signal library so GUI startup reaches the setsid probe.
                        library = PROJECT / 'private-process-signals.sh'
                        (Path(work) / library.name).write_bytes(library.read_bytes())
                        (Path(work) / 'private-process-supervisor.py').touch()
                    result = subprocess.run(['bash', '-s', '--', fault, role], input=script.encode(),
                                            cwd=work, capture_output=True, timeout=5)
                    if role == 'gui':
                        message = message[0].upper() + message[1:]
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (status, b'', f'Error: {message}\n'.encode()))

    def test_machine_reply_failure_names_the_output_channel(self):
        command = [sys.executable, '-IB', str(HELPER), 'media-local-safe',
                   '--output-dir', '/dev/shm', '--print-verdict']
        with open('/dev/full', 'wb', buffering=0) as full:
            saturated = subprocess.run(command, stdout=full, stderr=subprocess.PIPE, timeout=10)
        closed = subprocess.run(['bash', '-c', 'exec "$@" >&-', 'closed-stdout', *command],
                                capture_output=True, timeout=10)
        self.assertEqual(closed.stdout, b'')
        for result, code in ((saturated, b'ENOSPC'), (closed, b'EBADF')):
            with self.subTest(code=code):
                self.assertEqual(result.returncode, 70)
                self.assertIn(b'[IO_ERROR]', result.stderr)
                self.assertIn(code, result.stderr)
                self.assertIn(b'standard output', result.stderr)
                self.assertIn(b'Action: Check the result channel', result.stderr)
                self.assertNotIn(b'storage', result.stderr)
                self.assertNotIn(b'free space', result.stderr)
        failed = subprocess.run([*command[:5], '/dev/null', '--print-verdict'],
                                capture_output=True, timeout=10)
        self.assertEqual((failed.returncode, failed.stdout), (70, b''))
        self.assertIn(b'operating-system failure', failed.stderr)
        self.assertNotIn(b'result channel', failed.stderr)

    def test_explicit_storage_verdict_requires_a_successful_probe_and_write(self):
        def probe(directory, *, explicit=True, output=subprocess.PIPE):
            args = [sys.executable, '-IB', str(HELPER), 'media-local-safe', '--output-dir', directory]
            if explicit:
                args.append('--print-verdict')
            return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=output,
                                  stderr=subprocess.PIPE, timeout=10)

        for path, old_status, verdict in (('/dev/shm', 0, b'local\n'), ('/proc', 1, b'workspace\n')):
            with self.subTest(path=path):
                legacy = probe(path, explicit=False)
                self.assertEqual((legacy.returncode, legacy.stdout, legacy.stderr), (old_status, b'', b''))
                result = probe(path)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, verdict, b''))
                with open('/dev/full', 'wb', buffering=0) as full:
                    failed = probe(path, output=full)
                    self.assertEqual(failed.returncode, 70, failed.stderr)
                    self.assertIn(b'[IO_ERROR]', failed.stderr)
        for invalid in ('relative', '..', '/dev/../proc', ''):
            with self.subTest(invalid=invalid):
                legacy = probe(invalid, explicit=False)
                self.assertEqual((legacy.returncode, legacy.stdout, legacy.stderr), (1, b'', b''))
                refused = probe(invalid)
                self.assertEqual((refused.returncode, refused.stdout), (65, b''))
                self.assertIn(b'absolute physical path', refused.stderr)
        # A non-directory fails the actual open, independently of the temporary directory's mount.
        self.assertEqual(probe('/dev/null', explicit=False).returncode, 1)
        failed = probe('/dev/null')
        self.assertEqual((failed.returncode, failed.stdout), (70, b''))
        self.assertIn(b'[IO_ERROR]', failed.stderr)

    def test_only_confirmed_workspace_verdict_selects_a_private_workspace(self):
        """Neither an exit code nor a partial record can move a resumable partial file."""
        engine = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(engine.endswith('main "$@"\n'))
        actor = engine.removesuffix('main "$@"\n') + r'''
PRIVATE_ARIA2_HELPER=helper OUTPUT_DIR=$PWD MACHINE_PROGRESS=true helper_status=$1 payload=$2
acquire_output_lock() { [[ $1 == "$PWD" ]] || exit 98; }
report_abandoned_private_aria2_staging() { printf 'local\n'; }
python3() {
    [[ $1 == -I && $2 == -B && $3 == helper ]] || exit 97
    if [[ $4 == private-root && $# == 5 && $5 == --disk ]]; then
        printf '%s\n' "$PWD"
        return
    fi
    [[ $# == 7 && $4 == media-local-safe && $5 == --output-dir &&
        $6 == "$PWD" && $7 == --print-verdict ]] || exit 96
    printf '%b' "$payload" || exit 95
    return "$helper_status"
}
prepare_output_directory
'''
        cases = [(0, value) for value in ('local\n', 'workspace\n', '', 'work', 'local',
                                          'workspace\n\n', 'other\n', 'local\r\n', r'local\0\n')]
        cases.extend((status, 'workspace\n') for status in (1, 2, 65, 70, 129, 130, 137, 143))
        cases.append((1, ''))
        for status, payload in cases:
            with self.subTest(status=status, payload=payload), tempfile.TemporaryDirectory() as work:
                result = subprocess.run(['bash', '-s', '--', str(status), payload], cwd=work, input=actor,
                                        text=True, capture_output=True, timeout=5)
                local = not status and payload == 'local\n'
                workspace = not status and payload == 'workspace\n'
                expected = status if status in (129, 130, 143) else 0 if local or workspace else 73
                self.assertEqual(result.returncode, expected, result.stderr)
                output = 'local\n' if local else 'YTDLP_STORAGE|local-disk\n' if workspace else ''
                self.assertEqual(result.stdout, output)
                self.assertEqual(len(list(Path(work).iterdir())), int(workspace))
                if expected == 73:
                    self.assertIn('unable to select the media workspace', result.stderr)
                elif workspace:
                    self.assertIn('requires local disk staging', result.stderr)
                else:
                    self.assertEqual(result.stderr, '')

    def test_interrupted_storage_roots_keep_the_helper_status(self):
        """A usable path cannot override a failed metadata, coordination or disk probe."""
        engine = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(engine.endswith('main "$@"\n'))
        actor = engine.removesuffix('main "$@"\n') + r'''
PRIVATE_ARIA2_HELPER=helper OUTPUT_DIR=$PWD XDG_RUNTIME_DIR=$PWD phase=$1 helper_status=$2
if [[ $phase == disk ]]; then
    acquire_output_lock() { [[ $1 == "$PWD" ]] || exit 98; }
fi
python3() {
    [[ $1 == -I && $2 == -B && $3 == helper ]] || exit 97
    case "$phase:$4:$#:${5-}" in
        coordination:private-root:4: | coordination-nul:private-root:4:) printf '%s\n' "$PWD"; return ;;
        coordination-nul:coordination-roots:4:)
            printf 'reached %s\n' "$phase" >&2
            printf '%s\0\n' "$PWD" || exit 94
            return "$helper_status"
            ;;
        disk:media-local-safe:7:--output-dir) printf 'workspace\n'; return ;;
        metadata:private-root:4: | coordination:coordination-roots:4: | disk:private-root:5:--disk) ;;
        *) exit 96 ;;
    esac
    printf 'reached %s\n' "$phase" >&2
    printf '%s\n' "$PWD"
    return "$helper_status"
}
prepare_output_directory
exit 95
'''
        for phase in ('metadata', 'coordination', 'disk', 'coordination-nul'):
            statuses = (143,) if phase == 'coordination-nul' else (1, 65, 70, 129, 130, 137, 143)
            for status in statuses:
                with self.subTest(phase=phase, status=status), tempfile.TemporaryDirectory() as work:
                    result = subprocess.run(['bash', '-s', '--', phase, str(status)], cwd=work, input=actor,
                                            text=True, capture_output=True, timeout=5)
                    expected = status if status in (129, 130, 143) else 73
                    self.assertEqual((result.returncode, result.stdout), (expected, ''), result.stderr)
                    marker = f'reached {phase}\n'
                    if expected == 73:
                        self.assertTrue(result.stderr.startswith(marker + 'Error: '), result.stderr)
                    else:
                        self.assertEqual(result.stderr, marker)
                    self.assertEqual(list(Path(work).iterdir()), [])

    def test_workspace_space_check_stops_before_transfer(self):
        """An unsuccessful check or an interruption is not evidence that the disk is full."""
        engine = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(engine.endswith('main "$@"\n'))
        actor = engine.removesuffix('main "$@"\n') + r'''
parse_arguments() {
    PRIVATE_ARIA2_HELPER=helper PRIVATE_ARIA2_PLAN=plan OUTPUT_DIR=work
    MEDIA_WORKSPACE=$1 helper_status=$2
}
resolve_requested_url() { :; }
validate_mode_selection() { :; }
initialize_runtime_dependencies() { :; }
prepare_output_directory() { :; }
prepare_private_work_files() { :; }
configure_download_options() { :; }
plan_selected_transport() { :; }
acquire_resource_reservations() { :; }
python3() {
    [[ $# == 8 && $1 == -I && $2 == -B && $3 == helper && $4 == check-space &&
        $5 == --plan && $6 == plan && $7 == --output-dir && $8 == work ]] || exit 98
    printf 'checked\n'
    return "$helper_status"
}
configure_download_reporting() { :; }
execute_selected_transport() { printf 'transfer\n'; }
finalize_download() { :; }
cleanup() { :; }
main "$@"
'''
        for status in (0, 1, 2, 65, 70, 129, 130, 137, 143):
            with self.subTest(status=status):
                result = subprocess.run(['bash', '-s', '--', 'work', str(status)], input=actor,
                                        text=True, capture_output=True, timeout=5)
                expected = status if status in (0, 129, 130, 143) else 73
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertEqual(result.stdout, 'checked\n' if status else 'checked\ntransfer\n')
                if expected == 73:
                    self.assertIn('unable to confirm available space', result.stderr)
                else:
                    self.assertEqual(result.stderr, '')
        local = subprocess.run(['bash', '-s', '--', '', '143'], input=actor,
                               text=True, capture_output=True, timeout=5)
        self.assertEqual((local.returncode, local.stdout, local.stderr), (0, 'transfer\n', ''))

    def test_interrupted_transport_helper_stops_before_transfer(self):
        """A valid-looking reply cannot override the helper or a pending engine stop."""
        engine = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(engine.endswith('main "$@"\n'))
        actor = engine.removesuffix('main "$@"\n') + r'''
python3() {
    [[ $1 == -I && $2 == -B && $3 == helper && $4 == "$phase" ]] || return 92
    [[ $phase != build || $SIGNAL_REGISTRATION_ACTIVE == true ]] || return 91
    if [[ $YOUTUBE_HLS_FIREFOX == true ]]; then
        [[ " $* " == *' --mode video '* && " $* " == *' --hls '* ]] || return 90
    fi
    printf '%s\n' "$phase" >&2
    if [[ $payload == *'<NUL>'* ]]; then
        printf '%s\0%s' "${payload%%<NUL>*}" "${payload#*<NUL>}" || return 93
    else
        printf '%s' "$payload" || return 93
    fi
    if [[ $stop == yes ]]; then kill -TERM "$engine_pid" || return 94; fi
    return "$helper_status"
}
run_supervised_ytdlp() {
    [[ $phase == classify && " $* " == *' --skip-download '* ]] || exit 99
    DOWNLOAD_STATUS=0
}
get_path_identity() { exit 95; }
run_supervised_command() { exit 96; }
parse_arguments() {
    phase=$1 payload=$2 helper_status=$3 stop=$4 engine_pid=$BASHPID
    PRIVATE_ARIA2_HELPER=helper PRIVATE_ARIA2_PLAN=/dev/null
    MODE=audio MACHINE_PROGRESS=false YOUTUBE_HLS_FIREFOX=false
    if [[ ${5-} == hls ]]; then MODE=video YOUTUBE_HLS_FIREFOX=true; fi
    OUTPUT_DIR=. PRIVATE_TRANSPORT=direct YTDLP_BIN=unused YT_DLP_OPTIONS=()
    case $phase in
        classify) plan_selected_transport ;;
        build) execute_selected_transport ;;
        check-native-final) PRIVATE_TRANSPORT=native; execute_selected_transport ;;
        *) exit 98 ;;
    esac
    exit 97
}
main "$@"
'''
        for command, frame, failure in (
            ('classify', 'transport=direct\ntransfer_count=1\n', 'unable to classify'),
            ('check-native-final', '/destination/audio.m4a\n', 'unable to validate'),
            ('build', 'owned 1:2 3:4\n.', 'unable to build'),
        ):
            for status, payload in ((129, ''), (130, frame[:4]), (143, frame), (70, frame), (1, frame)):
                with self.subTest(command=command, status=status):
                    result = subprocess.run(['bash', '-s', '--', command, payload, str(status), 'no'],
                                            input=actor, text=True, capture_output=True, timeout=5)
                    collision = status == 1 and command != 'classify'
                    expected = status if collision or status in (129, 130, 143) else 65
                    self.assertEqual(result.returncode, expected, result.stderr)
                    self.assertEqual(result.stdout, '')
                    self.assertTrue(result.stderr.startswith(f'{command}\n'), result.stderr)
                    if collision:
                        self.assertIn('destination already exists', result.stderr)
                    elif expected == 65:
                        self.assertIn(failure, result.stderr)
                    else:
                        self.assertEqual(result.stderr, f'{command}\n')
        # HLS forwards the status directly. Only a rejecting reader can turn
        # the producer's broken pipe into a malformed reply.
        complete = '/destination/video.mp4\n'
        malformed = '/destination/vid<NUL>eo.mp4\n'
        for status, payload, expected in ((141, complete, 141), (141, malformed, 65),
                                          (1, malformed, 1), (143, malformed, 143)):
            with self.subTest(profile='hls', status=status, payload=payload):
                result = subprocess.run(['bash', '-s', '--', 'check-native-final', payload, str(status), 'no', 'hls'],
                                        input=actor, text=True, capture_output=True, timeout=5)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (expected, '', 'check-native-final\n'))
        pending = subprocess.run(['bash', '-s', '--', 'build', 'owned', '130', 'yes'],
                                 input=actor, text=True, capture_output=True, timeout=5)
        self.assertEqual((pending.returncode, pending.stdout, pending.stderr), (143, '', 'build\n'))

    def test_engine_protocol_tokens_ignore_inherited_case_matching(self):
        """A valid receipt must reach identity checks even in a case-folding parent."""
        engine = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(engine.endswith('main "$@"\n'))
        actor = engine.removesuffix('main "$@"\n') + r'''
cleanup() { :; }
run_supervised_ytdlp() {
    if [[ $phase == check-native-final ]]; then
        printf '%s\0' "$@"
        exit 0
    fi
    DOWNLOAD_STATUS=0
}
python3() {
    test "$1 $2 $3 $4" = "-I -B helper $phase" || return 92
    printf 'injected %s\n' "$phase" >&2
    [[ $payload != '<COLLISION>' ]] || return 1
    if [[ $payload == *'<NUL>'* ]]; then
        printf '%s\0%s' "${payload%%<NUL>*}" "${payload#*<NUL>}"
    else
        printf '%s' "$payload"
    fi
}
get_path_identity() { return 1; }
parse_arguments() {
    phase=$1 payload=$2
    if [[ $payload == '<READ-TIMEOUT>' || $payload == '<READ-EOF>' ||
        $payload == '<READ-EXTRA>' || $payload == '<SHORT-EXTRA>' ]]; then
        fault=$payload
        payload=$'transport=native\ntransfer_count=1\n'
        if [[ $fault == '<READ-EXTRA>' || $fault == '<SHORT-EXTRA>' ]]; then payload+=$'transport=direct\n'; fi
        exec 3>&2
        read() {
            local code=0
            builtin read "$@" || code=$?
            # A complete reply, including the final dot, cannot override a read error.
            if [[ $fault == '<READ-TIMEOUT>' && ${!#} == reply_bytes ]]; then
                [[ $code == 1 && $reply_bytes == "$payload." ]] || exit 97
                printf 'capture read 142\n' >&3 || exit 96
                return 142
            fi
            # The other faults target the second scan, after the bounded capture.
            if [[ ${!#} == classification_line &&
                ( ( $fault == '<READ-EOF>' && $code == 1 ) ||
                  ( $fault != '<READ-EOF>' && $code == 0 && $classification_line == transport=direct ) ) ]]; then
                if [[ $fault == '<SHORT-EXTRA>' ]]; then
                    printf 'classification read 1\n' >&3 || exit 96
                    return 1
                fi
                printf 'classification read 74\n' >&3 || exit 96
                return 74
            fi
            return "$code"
        }
    fi
    if [[ $payload == '<MAX-REPLY>' || $payload == '<OVER-REPLY>' ]]; then
        # The engine adds one byte before its bounded read.
        header=$'owned 1:2 3:4\n'
        size=65534
        if [[ $payload == '<OVER-REPLY>' ]]; then size=65535; fi
        printf -v payload '%s%*s\n.' "$header" "$((size - ${#header} - 2))" ''
    fi
    if [[ $payload == '<END-ERROR>' ]]; then
        payload=$'owned 1:2 3:4\n.'
        printf() {
            if [[ $# == 1 && $1 == . ]]; then
                builtin printf 'end failed\n' >&2
                return 1
            fi
            builtin printf "$@"
        }
    fi
    PRIVATE_ARIA2_HELPER=helper PRIVATE_ARIA2_PLAN=/dev/null
    MODE=audio MACHINE_PROGRESS=false YOUTUBE_HLS_FIREFOX=false
    OUTPUT_DIR=. YTDLP_BIN=unused YT_DLP_OPTIONS=()
    PRIVATE_TRANSPORT=direct
    case $phase in
        classify) plan_selected_transport; printf '%s %s\n' "$PRIVATE_TRANSPORT" "$PRIVATE_TRANSFER_COUNT" ;;
        resource-plan) acquire_resource_reservations ;;
        build) execute_selected_transport ;;
        check-native-final) PRIVATE_TRANSPORT=native; execute_selected_transport ;;
        private-root) resolve_lock_root; [[ $OUTPUT_LOCK_ROOT == /tmp ]] || exit 94 ;;
        coordination-roots) resolve_coordination_roots; [[ $RESOURCE_LOCK_ROOT == /tmp ]] || exit 95 ;;
        *) exit 93 ;;
    esac
    exit 0
}
shopt -q nocasematch || exit 83
main "$@"
'''
        for command, payload, status, diagnostic in (
            ('classify', 'transport=direct\ntransfer_count=1\n', 0, ''),
            ('classify', 'transfer_count=16\ntransport=native\n', 0, ''),
            ('classify', 'transport=isolated\ntransfer_count=2\n', 0, ''),
            ('classify', 'transport=Isolated\ntransfer_count=2\n', 65, 'an invalid transport'),
            ('private-root', '/tmp\n', 0, ''),
            ('private-root', '/t<NUL>mp\n', 73, 'no safe local private directory'),
            ('private-root', '/tmp\n\n', 73, 'no safe local private directory'),
            ('coordination-roots', '/tmp\n', 0, ''),
            ('coordination-roots', '/t<NUL>mp\n', 73, 'unable to authenticate every historical'),
            ('check-native-final', '/destination/audio.m4a', 65, 'unable to validate the native'),
            ('check-native-final', '/destination/audio.m4a\nextra\n', 65, 'unable to validate the native'),
            ('classify', 'transport=direct\ntransfer_count=1', 65, 'unable to classify'),
            ('classify', 'transport=direct\ntransfer_count=1\n\n', 65, 'unexpected output'),
            ('classify', 'transport=dir<NUL>ect\ntransfer_count=1\n', 65, 'unable to classify'),
            ('resource-plan', 'ow<NUL>ned 1:2 3:4\n.', 65, ''),
            ('resource-plan', 'owned 1:2 3:4\n.\n', 65, 'unable to acquire the media resource reservation safely.'),
            ('build', 'ow<NUL>ned 1:2 3:4\n.', 65, 'unable to build'),
            ('build', '<END-ERROR>', 65, 'unable to build'),
            ('build', '<COLLISION>', 1, 'destination already exists'),
            ('build', 'owned 1:2 3:4\n.\n', 65, 'invalid ownership receipt'),
            ('build', 'owned 1:2 3:4\nextra\n.', 65, 'invalid ownership receipt'),
            ('classify', 'transport=DIRECT\ntransfer_count=1\n', 65, 'an invalid transport'),
            ('classify', 'transport=\ntransport=direct\ntransfer_count=1\n', 65, 'an invalid transport'),
            ('classify', 'transport=native\ntransfer_count=1\ntransport=direct\n', 65, 'duplicate transports'),
            ('resource-plan', '<MAX-REPLY>', 73, 'private transfer plan or replay'),
            ('resource-plan', '<OVER-REPLY>', 65, ''),
            ('classify', '<READ-TIMEOUT>', 65, 'unable to classify the selected download transport.'),
            ('classify', '<READ-EOF>', 65, 'unable to classify the selected download transport.'),
            ('classify', '<READ-EXTRA>', 65, 'unable to classify the selected download transport.'),
            ('classify', '<SHORT-EXTRA>', 65, 'unable to classify the selected download transport.'),
            ('classify', 'transfer_count=1\ntransfer_count=2\n', 65, 'duplicate transfer counts'),
            ('classify', 'transfer_count=17\n', 65, 'invalid transfer count'),
            ('classify', 'transfer_count=1\n', 65, 'did not return a transport'),
            ('classify', 'TRANSPORT=native\ntransfer_count=1\n', 65, 'unexpected output'),
            ('classify', 'transport=native\nTRANSFER_COUNT=1\n', 65, 'unexpected output'),
            ('resource-plan', 'owned 1:2 3:4\n.', 73, 'private transfer plan or replay'),
            ('resource-plan', 'OWNED 1:2 3:4\n.', 65, 'unable to acquire the media resource reservation safely.'),
            ('build', 'owned 1:2 3:4\n.', 13, 'authenticate the private aria2 transfer files'),
            ('build', 'OWNED 1:2 3:4\n.', 65, 'invalid ownership receipt'),
        ):
            with self.subTest(command=command, payload=payload):
                result = subprocess.run(['bash', '-O', 'nocasematch', '-s', '--', command, payload],
                                        input=actor, text=True, capture_output=True, timeout=5)
                marker = f'injected {command}\n'
                self.assertEqual(result.stderr.count(marker), 1)
                self.assertEqual(result.stderr.count('end failed\n'), int(payload == '<END-ERROR>'))
                if payload == '<READ-TIMEOUT>':
                    self.assertEqual(result.stderr, marker + f'capture read 142\nError: {diagnostic}\n')
                failed_read = payload in ('<READ-EOF>', '<READ-EXTRA>')
                self.assertEqual(result.stderr.count('classification read 74\n'), int(failed_read))
                self.assertEqual(result.stderr.count('classification read 1\n'), int(payload == '<SHORT-EXTRA>'))
                if failed_read or payload == '<SHORT-EXTRA>':
                    code = 74 if failed_read else 1
                    self.assertEqual(result.stderr, marker + f'classification read {code}\nError: {diagnostic}\n')
                self.assertEqual(result.returncode, status, result.stderr)
                expected = {'transfer_count=16': 'native 16\n', 'transport=isolated': 'isolated 2\n'}.get(
                    payload.partition('\n')[0], 'direct 1\n')
                self.assertEqual(result.stdout, expected if command == 'classify' and status == 0 else '')
                if diagnostic:
                    self.assertIn(diagnostic, result.stderr)
                else:
                    self.assertEqual(result.stderr, marker)

        # Collation ranges can include non-ASCII digits in a language locale.
        locales = subprocess.check_output(['locale', '-a'], env=dict(os.environ, LC_ALL='C'), text=True).splitlines()
        for language in ('C', 'fr_FR.utf8'):
            if language not in locales:
                with self.subTest(language=language):
                    self.skipTest(f'{language} collation is unavailable')
                continue
            for command, payload, output, error in (
                ('classify', 'transport=direct\ntransfer_count=12\n', 'direct 12\n', ''),
                ('classify', 'transport=direct\ntransfer_count=1٢\n', '',
                 'the private transfer classifier returned an invalid transfer count.'),
                ('check-native-final', '/destination/audio.m4a\n',
                 'unused\0--output\0/destination/audio.m4a\0--format\0(ba/b)[ext=m4a]\0'
                 '--load-info-json\0/transfer-plan.json\0', ''),
                ('check-native-final', '/destination/audio.m٤a\n', '', 'unable to validate the native audio extension.'),
            ):
                with self.subTest(language=language, command=command, payload=payload):
                    result = subprocess.run(['bash', '-O', 'nocasematch', '-s', '--', command, payload],
                                            input=actor.encode(), env=dict(os.environ, LC_ALL=language),
                                            capture_output=True, timeout=5)
                    diagnostic = f'injected {command}\n' + (f'Error: {error}\n' if error else '')
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (65 if error else 0, output.encode(), diagnostic.encode()))

    def test_url_whitespace_and_controls_are_locale_independent(self):
        """Keep the supplied URL private and verify what reaches the next step."""
        engine = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(engine.endswith('main "$@"\n'))
        dialog = gui_dialog_functions() + r'''
RUNTIME_TMPDIR=$PWD
original=$LC_ALL
shopt -s nocasematch
exec 3>&1
exec_zenity() {
    test "$1" = --entry && test "$LC_ALL" = "$original" || exit 81
    printf '%s\n' "$payload" || exit 88
    printf 'entered\n' >&3
}
show_error() {
    test "$LC_ALL" = "$original" || exit 82
    case $1 in
        'The URL must not contain line breaks.') echo break ;;
        'The URL must start with http:// or https://.'*) echo syntax ;;
        'URLs containing user information are not accepted.') echo authority ;;
        *) exit 83 ;;
    esac
}
URL=untouched
set +e
select_url URL
status=$?
test "$LC_ALL" = "$original" || exit 84
if ((status == 0)); then
    test "$URL" = "$expected" || exit 85
    echo accepted
else
    test "$URL" = untouched || exit 86
fi
exit "$status"
'''
        cli = engine.removesuffix('main "$@"\n') + r'''
original=$LC_ALL
URL_FILE=''
POSITIONAL_ARGUMENTS=("$payload")
echo positional
resolve_requested_url
[[ $LC_ALL == "$original" && $URL == "$expected" && $URL_HOST == media.invalid ]] || exit 87
echo accepted
'''
        syntax = 'provide a URL beginning with http:// or https://.'
        control = 'the URL must not contain control characters.'
        line_break = 'the URL must not contain line breaks.'
        expected = 'https://media.invalid/été%20x'
        locales = subprocess.check_output(['locale', '-a'], timeout=5).splitlines()
        for name, value, gui_status, message, cli_message in (
            ('ordinary', expected, 0, 'accepted', ''),
            # In Big5 the last byte of this UTF-8 character can pair with the following @.
            ('authority', 'https://两@www.arte.tv/vidéo', 2, 'authority',
             'URLs containing user information are not accepted.'),
            ('path-at', 'https://media.invalid/@text', 0, 'accepted', ''),
            ('query-at', 'https://media.invalid?x=@text', 0, 'accepted', ''),
            ('fragment-at', 'https://media.invalid#x=@text', 0, 'accepted', ''),
            ('http', expected.replace('https:', 'http:'), 0, 'accepted', ''),
            ('scheme', expected.replace('https:', 'HTTPS:'), 2, 'syntax', syntax),
            ('padding', ' \u2003' + expected + ' ', 0, 'accepted', syntax),
            ('interior', expected + '\u2003end', 2, 'syntax', syntax),
            ('LF', expected + '\n', 2, 'break', line_break),
            ('CR', expected + '\r', 2, 'break', line_break),
            ('BEL', expected + '\a', 2, 'syntax', control),
            ('TAB', '\t' + expected, 2, 'syntax', control),
        ):
            languages = ['C', 'C.UTF-8']
            if name == 'authority' and b'zh_TW.big5' in locales:
                languages.append('zh_TW.big5')
            for language in languages:
                for actor, status, stdout, stderr in (
                    (dialog, gui_status, 'entered\n' + message + '\n', ''),
                    (cli, 2 if cli_message else 0, 'positional\n' + ('' if cli_message else 'accepted\n'),
                     'Error: ' + cli_message + '\n' if cli_message else ''),
                ):
                    with self.subTest(case=name, language=language, gui=actor is dialog), \
                            tempfile.TemporaryDirectory() as work:
                        accepted = expected if name == 'padding' else value
                        script = f'expected={shlex.quote(accepted)}\npayload={shlex.quote(value)}\n' + actor
                        result = subprocess.run(['bash', '-s'], input=script.encode(), cwd=work, capture_output=True,
                                                env=dict(os.environ, LC_ALL=language), timeout=5)
                        self.assertEqual((result.returncode, result.stdout, result.stderr),
                                         (status, stdout.encode(), stderr.encode()))
                        self.assertEqual(list(Path(work).iterdir()), [])

    def test_youtube_menu_uses_ascii_host_matching(self):
        source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
expected_locale=$LC_ALL
LAST_PROFILE=video
for separator in / '?' '#'; do
    url_is_youtube "https://media.invalid${separator}x=.youtube.com" && exit 87
    url_is_arte "https://media.invalid${separator}x=.arte.tv" && exit 88
done
unset reply
run_zenity_capture() {
    [[ $1 == selected && $2 == --list && $3 == --radiolist ]] || exit 81
    local destination=$1
    shift
    while [[ ${1-} == --* ]]; do shift; done
    test "$#" = 4 && test "$1" = TRUE && test "$3" = FALSE || exit 82
    if test "$youtube" = true; then
        test "$2" = "$PROFILE_LABEL_YOUTUBE_HLS" || exit 85
    else
        test "$2" = "$PROFILE_LABEL_VIDEO" || exit 86
    fi
    test "$4" = "$PROFILE_LABEL_AUDIO" && test "$LC_ALL" = "$expected_locale" || exit 83
    invoked=yes
    printf -v "$destination" '%s' "${reply-$2}"
    ZENITY_STATUS=0
}
for host in 'YOUTUBE-NOCOOKIE.COM' 'www.YOUTUBE-NOCOOKIE.COM.:443' 'youtu.be' \
            'YOUTUBE.COM.example.invalid' 'YOUTUBE-NOCOOKIE.COM' 'www.YOUTUBE-NOCOOKIE.COM.:443'; do
    code=0
    url_is_youtube "https://$host/vidéo" || code=$?
    youtube=false
    if ((code == 0)); then youtube=true; fi
    chosen=unset
    select_profile chosen "$youtube"
    printf '%s %s\n' "$code" "$chosen"
done
shopt -s nocasematch
for youtube in false true; do
    for reply in "$PROFILE_LABEL_VIDEO" "$PROFILE_LABEL_YOUTUBE_HLS" "$PROFILE_LABEL_AUDIO" \
        "${PROFILE_LABEL_VIDEO,}" "${PROFILE_LABEL_YOUTUBE_HLS,}" "${PROFILE_LABEL_AUDIO,}"; do
        chosen=unset
        invoked=no
        code=0
        select_profile chosen "$youtube" || code=$?
        test "$invoked" = yes && shopt -q nocasematch || exit 84
        printf '%s %s\n' "$code" "$chosen"
    done
done
'''
        locales = subprocess.run(['locale', '-a'], capture_output=True, check=True, timeout=5).stdout.splitlines()
        for language in ['C', 'C.UTF-8'] + (['tr_TR.utf8'] if b'tr_TR.utf8' in locales else []):
            with self.subTest(language=language):
                result = subprocess.run(['bash', '-s'], input=actor.encode(), capture_output=True,
                                        env=dict(os.environ, LC_ALL=language), timeout=5)
                self.assertEqual((result.returncode, result.stderr), (0, b''))
                self.assertEqual(result.stdout, b'0 youtube-hls\n' * 3 + b'1 video\n' * 3
                                 + b'0 video\n2 unset\n0 audio\n' + b'2 unset\n' * 3
                                 + b'2 unset\n0 youtube-hls\n0 audio\n' + b'2 unset\n' * 3)

    def test_folder_capture_rejects_nul_and_size_changes(self):
        functions = gui_dialog_functions()
        actor = functions + r'''
answer=unchanged
set +e
read_zenity_output answer capture "$1" folder
code=$?
set -e
printf 'returned %s\n' "$answer"
exit "$code"
'''
        with tempfile.TemporaryDirectory() as work:
            capture = Path(work) / 'capture'
            for content, size in ((b'abc\0d\n', 6), (b'abc\n', 5), (b'abc\n', 3), (b'abc', 3)):
                with self.subTest(content=content, size=size):
                    capture.write_bytes(content)
                    result = subprocess.run(['bash', '-s', '--', str(size)], input=actor.encode(),
                                            cwd=work, capture_output=True, timeout=5)
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (1, b'returned unchanged\n', b''))

        # Exercise the same byte boundary through the public dialog paths.
        # Change only the measured stdout, after stat emitted the real size.
        dialog = functions + r'''
RUNTIME_TMPDIR=$PWD
fault=$1
exec 3>&1
trap cleanup EXIT
exec_zenity() {
    printf 'called %s\n' "$1" >&3
    case $fault in
        empty) ;;
        unicode) printf 'été%%\n' ;;
        limit) printf '%65535s\n' x ;;
        *) printf 'abc\n\n' ;;
    esac
}
stat() {
    command stat "$@" || return 81
    if [[ $# == 4 && $1 == -c && $2 == %s && $3 == -- && $4 == "$PWD"/zenity-capture.????????/stdout ]]; then
        case $fault in
            missing) command rm -- "$4" || return 82 ;;
            short) printf 'z\n' >"$4" || return 83 ;;
            grown) printf '%65536s' a >>"$4" || return 84 ;;
            nul) printf 'a\0bc\n' >"$4" || return 85 ;;
            normal | limit | empty | unicode) ;;
            *) return 86 ;;
        esac
        printf 'measured %s\n' "$fault" >&3
    fi
}
answer=''
if [[ $2 == --error ]]; then
    show_error controlled
else
    answer=stale
    set +e
    run_zenity_capture answer "$2"
    code=$?
    set -e
    [[ $code == 0 ]] || exit 87
fi
if [[ $ZENITY_STATUS == 70 ]]; then
    [[ $ZENITY_ERROR == 'Unable to read Zenity output safely.' ]] || exit 88
else
    [[ -z $ZENITY_ERROR ]] || exit 89
fi
printf 'result %s\n%s' "$ZENITY_STATUS" "$answer"
exit 65
'''
        for option, fault, status, output in (
            ('--file-selection', 'normal', 0, b'abc\n'), ('--entry', 'normal', 0, b'abc\n'),
            ('--entry', 'empty', 0, b''), ('--entry', 'limit', 0, b' ' * 65534 + b'x'),
            ('--entry', 'short', 70, b''), ('--entry', 'grown', 70, b''),
            ('--entry', 'nul', 70, b''), ('--entry', 'missing', 70, b''),
            ('--error', 'missing', 70, b''), ('--error', 'normal', 0, b''),
            ('--entry', 'unicode', 0, 'été%'.encode('utf-8')),
            ('--list', 'normal', 0, b'abc'), ('--list', 'empty', 0, b''),
            ('--list', 'limit', 0, b' ' * 65534 + b'x'),
            ('--list', 'unicode', 0, 'été%'.encode('utf-8')),
        ):
            locales = ('C', 'C.UTF-8') if fault == 'unicode' else ('C.UTF-8',)
            for language in locales:
                with self.subTest(option=option, fault=fault, locale=language), tempfile.TemporaryDirectory() as work:
                    result = subprocess.run(['bash', '-s', '--', fault, option], input=dialog.encode('utf-8'),
                                            env=dict(os.environ, LC_ALL=language), cwd=work,
                                            capture_output=True, timeout=10)
                    expected = f'called {option}\nmeasured {fault}\nresult {status}\n'.encode() + output
                    warning = b'Error: controlled\n' if option == '--error' and status == 70 else b''
                    self.assertEqual(result.returncode, 65)
                    self.assertEqual(result.stdout, expected)
                    self.assertEqual(result.stderr, warning)
                    self.assertEqual(list(Path(work).iterdir()), [])

    def test_folder_selection_preserves_the_path_or_rejects_line_breaks(self):
        engine = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(engine.endswith('main "$@"\n'))
        cli = engine.removesuffix('main "$@"\n') + r'''
OUTPUT_DIR=$PWD/$1
acquire_output_lock() {
    [[ $# == 1 && $1 == "$FINAL_OUTPUT_DIR" ]] || exit 81
    printf 'lock %s\n' "$1"
    exit 0
}
prepare_output_directory
exit 82
'''
        actor = gui_dialog_functions() + r'''
RUNTIME_TMPDIR=$PWD
answer=unchanged
choice=$1
exec 3>&1
exec_zenity() {
    [[ $1 == --file-selection && $2 == --directory && $4 == "--filename=$PWD/" ]] || exit 81
    printf 'selected\n' >&3
    printf '%s\n' "$PWD/$choice"
}
show_error() { printf 'error %s\n' "$1"; }
set +e
select_output_dir answer "$PWD"
code=$?
set -e
printf 'result %s\n' "$answer"
exit "$code"
'''
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            valid = root / 'dossier été %'
            valid.mkdir()
            for name in ('folder', 'folder\n', 'folder\nprofile=video', 'folder\r'):
                (root / name).mkdir()
            # Keep the destination valid to isolate the check before resolving a link.
            for link in ('valid', 'valid\n', 'valid\r'):
                (root / link).symlink_to(valid)
            (root / 'alias').symlink_to('folder\n')
            (root / 'record').symlink_to('folder\nprofile=video')
            (root / 'carriage').symlink_to('folder\r')
            for name in ('valid', 'valid\n', 'valid\r', 'folder\n', 'alias', 'record', 'carriage'):
                with self.subTest(name=name, entry='engine'):
                    result = subprocess.run(['bash', '-s', '--', name], input=cli.encode(), cwd=root,
                                            capture_output=True, timeout=5)
                    if name == 'valid':
                        self.assertEqual((result.returncode, result.stdout), (0, b'lock ' + os.fsencode(valid) + b'\n'))
                    else:
                        self.assertEqual((result.returncode, result.stdout), (2, b''))
                        self.assertEqual(result.stderr, b'Error: the destination path must not contain line breaks.\n')
                with self.subTest(name=name, entry='gui'):
                    result = subprocess.run(['bash', '-s', '--', name], input=actor.encode(), cwd=root,
                                            capture_output=True, timeout=5)
                    if name == 'valid':
                        expected = b'selected\nresult ' + os.fsencode(valid) + b'\n'
                        self.assertEqual((result.returncode, result.stdout), (0, expected))
                    else:
                        expected = b'selected\nerror The path must not contain line breaks.\nresult unchanged\n'
                        self.assertEqual((result.returncode, result.stdout), (2, expected))
                    self.assertEqual(result.stderr, b'')
                    self.assertFalse(list(root.glob('zenity-capture.*')))

    def test_initial_folder_is_resolved_only_when_requested(self):
        source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
stop=$1
replies=("$2" 1)
LAST_OUTPUT_DIR=''
[[ $stop != previous ]] || LAST_OUTPUT_DIR=$PWD
exec 3>&1
xdg-user-dir() {
    [[ $1 == DOWNLOAD ]] || exit 81
    printf 'lookup\n' >&3
    printf '%s\n' "$PWD"
}
show_error() { printf 'error %s\n' "$@"; }
show_zenity_error() { printf 'zenity %s\n' "$@"; }
next_reply() {
    local code=${replies[0]}
    replies=("${replies[@]:1}")
    return "$code"
}
select_url() {
    printf 'url\n'
    if [[ $stop == url ]]; then next_reply; return; fi
    printf -v "$1" '%s' https://example.invalid/test
}
select_profile() {
    printf 'profile\n'
    if [[ $stop == profile ]]; then next_reply; return; fi
    printf -v "$1" '%s' audio
}
select_output_dir() {
    [[ $2 == "$PWD" ]] || exit 82
    printf 'folder\n'
    next_reply
}
save_settings() { exit 83; }
collect_download_request
exit 84
'''
        cases = [('previous', 1, 0, 'url\nprofile\nfolder\n')]
        for stop, title, prefix in (
            ('url', 'URL entry', 'url\n'),
            ('profile', 'profile selection', 'url\nprofile\n'),
            ('folder', 'folder selection', 'url\nprofile\nlookup\nfolder\n'),
        ):
            retry = 'error The selected profile is invalid.\n' if stop == 'profile' else ''
            cases.extend(((stop, 1, 0, prefix),
                          (stop, 2, 0, prefix + retry + stop + '\n'),
                          (stop, 5, 1, prefix + f'error The {title} dialog timed out.\n'),
                          (stop, 70, 1, prefix + f'zenity Zenity could not display the {title} dialog.\n')))
        for stop, reply, status, expected in cases:
            with self.subTest(stop=stop, reply=reply), tempfile.TemporaryDirectory() as work:
                result = subprocess.run(['bash', '-s', '--', stop, str(reply)], input=actor.encode(),
                                        cwd=work, capture_output=True, timeout=5)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (status, expected.encode(), b''))

    def test_initial_folder_requires_a_successful_single_path(self):
        source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
HOME=$PWD/home
mode=$1
[[ $mode != newline ]] || HOME+=$'\n'
exec 3>&1
xdg-user-dir() {
    [[ $# == 1 ]] || exit 81
    printf 'request %s\n' "$1" >&3
    case $1 in
        DOWNLOAD)
            cat -- response || exit 83
            printf 'emitted %s\n' "$mode" >&3
            if [[ $mode == failed ]]; then return 37; fi ;;
        VIDEOS)
            [[ $mode != newline && $mode != fallback ]] || return 37
            printf '%s\n' "$PWD/videos" ;;
        *) exit 82 ;;
    esac
}
selected=$(default_output_dir)
printf 'result %s\n' "$selected"
'''
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            # The HOME ending in LF and its neighbour are two distinct directories.
            for name in ('download', 'download\n', 'download\r', 'videos', 'home', 'home\n', 'home/Videos'):
                (root / name).mkdir()
            path = os.fsencode(root / 'download')
            for mode, payload in (('ok', path + b'\n'), ('failed', path + b'\n'),
                                  ('extra', path + b'\n\n'), ('truncated', path),
                                  ('nul', path[:-4] + b'\0load\n'), ('relative', b'download\n'),
                                  ('cr', path + b'\r\n'), ('fallback', b''), ('newline', b'')):
                with self.subTest(mode=mode):
                    (root / 'response').write_bytes(payload)
                    result = subprocess.run(['bash', '-s', '--', mode], input=actor.encode(), cwd=root,
                                            capture_output=True, timeout=5)
                    calls = b'request DOWNLOAD\nemitted ' + mode.encode('ascii') + b'\n'
                    if mode != 'ok':
                        calls += b'request VIDEOS\n'
                    destination = {'ok': 'download', 'fallback': 'home/Videos', 'newline': '/'}
                    expected = os.fsencode(root / destination.get(mode, 'videos'))
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout, calls + b'result ' + expected + b'\n')
                    self.assertEqual(result.stderr, b'')

    def test_legacy_staging_report_restores_glob_options(self):
        source = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
OUTPUT_DIR=$PWD
before=$BASHOPTS
report_abandoned_private_aria2_staging
[[ $BASHOPTS == "$before" ]] || exit 91
printf 'done\n'
'''
        for options in ('', 'nullglob', 'failglob', 'failglob:nullglob'):
            with self.subTest(options=options), tempfile.TemporaryDirectory() as work:
                previous = Path(work) / '.yt-dlp-aria2.aBCd1234'
                warning = b'Warning: preserving legacy staging for manual inspection: .yt-dlp-aria2.aBCd1234\n'
                for existing in (False, True):
                    if existing:
                        previous.mkdir()
                        inode = previous.stat().st_ino
                    result = subprocess.run(['bash', '-s'], input=actor.encode(), cwd=work, timeout=5,
                                            env=dict(PATH=os.defpath, HOME=work, BASHOPTS=options),
                                            capture_output=True)
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (0, b'done\n', warning if existing else b''))
                    if existing:
                        self.assertEqual(previous.stat().st_ino, inode)

    def test_retention_open_errors_preserve_exit_with_no_stderr_reader(self):
        source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
STATE_DIR=$PWD/state
TEMP_DIR=$STATE_DIR/session
LOG_FILE=$TEMP_DIR/live.log
fault=$1
mktemp() {
    local made
    made=$(command mktemp "$@") || exit 81
    case "$fault:${made##*/}" in
        identity:log-identity.*) chmod 400 -- "$made" && printf 'identity\n' >observed || exit 82 ;;
        pin:.download-*.log.part) chmod 000 -- "$made" && printf 'pin\n' >observed || exit 83 ;;
        write:.download-*.log.part) printf '%s\n' "$made" >pin || exit 84 ;;
    esac
    printf '%s\n' "$made"
}
stat() {
    if [[ $fault == write && $1 == -Lc && $2 == '%u:%a:%h:%s' &&
        ${FUNCNAME[2]-} == publish_retained_log && ! -e observed ]]; then
        local target
        target=$(<pin)
        [[ -f $target && ! -L $target && $target == "$STATE_DIR"/.download-*.log.part &&
            $target -ef ${!#} ]] || exit 85
        command stat "$@" || exit 86
        # Refuse the reopen after the last successful mode check.
        chmod 400 -- "$target" || exit 87
        printf 'write\n' >observed
        return 0
    fi
    command stat "$@"
}
trap cleanup EXIT
exit 130
'''
        # Root can open the mode-000 and mode-0400 fixtures.
        faults = ('normal',) if os.geteuid() == 0 else ('normal', 'identity', 'pin', 'write')
        for fault in faults:
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                state = root / 'state'
                state.mkdir(mode=0o700)
                session = state / 'session'
                session.mkdir(mode=0o700)
                (session / 'live.log').write_bytes(b'Synthetic fixture\n')
                reader, writer = os.pipe()
                os.close(reader)
                with os.fdopen(writer, 'wb') as sink:
                    result = subprocess.run(['bash', '-s', '--', fault], input=actor.encode(), cwd=root,
                                            stdout=subprocess.PIPE, stderr=sink, timeout=10)
                if fault != 'normal':
                    self.assertEqual((root / 'observed').read_bytes(), f'{fault}\n'.encode())
                self.assertEqual((result.returncode, result.stdout), (130, b''))
                self.assertNotIn(session, state.iterdir())
                self.assertEqual(len(list(state.glob('download-*.log'))), int(fault == 'normal'))

    def test_gui_directories_clear_inherited_setgid(self):
        """Keep exact private modes when the parent enables group inheritance."""
        source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
CONFIG_DIR="$PWD/parent/config" CONFIG_FILE="$PWD/parent/config/gui.conf"
STATE_DIR="$PWD/parent/state" RUNTIME_TMPDIR="$PWD/runtime"
PROFILE=audio OUTPUT_DIR=$PWD DOWNLOAD_SCRIPT=unused URL=https://example.invalid/fixture
show_error() { printf '%s\n' "$1" >&2; }
if [[ $1 == config ]]; then
    save_settings "$PWD" audio
    [[ -s $CONFIG_FILE ]] || exit 81
else
    prepare_gui_session
    [[ -f $LOG_FILE && -p $PROGRESS_PIPE && -s $URL_FILE ]] || exit 82
fi
printf 'ready\n'
'''
        for kind in ('config', 'state'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as work:
                root = Path(work).resolve()
                parent = root / 'parent'
                parent.mkdir(mode=0o700)
                parent.chmod(0o2700)
                (root / 'runtime').mkdir(mode=0o700)
                result = subprocess.run(['bash', '-s', '--', kind], input=actor.encode(),
                                        cwd=root, capture_output=True, timeout=5)
                self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o2700)
                self.assertEqual(stat.S_IMODE((parent / kind).stat().st_mode), 0o700)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b'ready\n', b''))

    def test_settings_publication_requires_both_writes(self):
        source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
CONFIG_DIR="$PWD/config"
CONFIG_FILE="$CONFIG_DIR/gui.conf"
refuse=$1
exec 3>&1
if [[ $refuse == open ]]; then
    mv() { exit 86; }
    mktemp() {
        command mktemp -d "$@" || exit 85
        builtin printf 'refused open\n' >&3
    }
elif [[ $refuse == chmod ]]; then
    mv() { exit 86; }
    chmod() {
        if [[ $2 == 600 ]]; then
            builtin printf 'refused chmod\n' >&2
            return 74
        fi
        command chmod "$@"
    }
elif [[ $refuse == mv ]]; then
    mv() { builtin printf 'refused mv\n' >&2; return 75; }
elif [[ $refuse == stat-* ]]; then
    # A later refusal must not mask a failed metadata read.
    private_directory_chain_is_safe() { builtin printf 'chain\n' >&3; }
    mktemp() { builtin printf 'temporary\n' >&3; return 1; }
    stat() {
        [[ $# == 4 && $1 == -c && $2 == %u:%a && $3 == -- && $4 == "$CONFIG_DIR" ]] || return 87
        builtin printf 'refused %s\n' "$refuse" >&3
        case $refuse in
            stat-failed)
                builtin printf '%s:700\n' "$EUID"
                builtin printf 'stat failed\n' >&2
                return 1 ;;
            stat-empty) return 0 ;;
            stat-partial) builtin printf '%s\n' "$EUID" ;;
            stat-mode) builtin printf '%s:70\n' "$EUID" ;;
            stat-extra) builtin printf '%s:700\nextra\n' "$EUID" ;;
            stat-owner) builtin printf '%s:700\n' "$((EUID + 1))" ;;
        esac
    }
fi
printf() {
    case $1 in
        'output_dir=%s\n') [[ $# == 2 && $2 == "$PWD" ]] || exit 81; field=folder ;;
        'profile=%s\n') [[ $# == 2 && $2 == audio ]] || exit 82; field=profile ;;
        *) builtin printf "$@"; return ;;
    esac
    if [[ $field == "$refuse" ]]; then
        builtin printf 'partial' || exit 83
        builtin printf 'refused %s\n' "$field" >&3 || exit 84
        return 74
    fi
    builtin printf "$@"
}
set +e
save_settings "$PWD" audio
status=$?
set -e
builtin printf 'returned %s\n' "$status"
exit "$status"
'''
        for field in ('folder', 'profile', 'open', 'chmod', 'mv', 'none', 'posix', 'posix-neighbor',
                      'stat-failed', 'stat-empty', 'stat-partial', 'stat-mode', 'stat-extra', 'stat-owner'):
            with self.subTest(field=field), tempfile.TemporaryDirectory(prefix='gui preferences % ') as work:
                root = Path(work).resolve()
                config = root / 'config'
                config.mkdir(mode=0o700)
                saved = config / 'gui.conf'
                saved.write_bytes(b'profile=video\n')
                original = saved.lstat()
                env = os.environ.copy()
                neighbor = root / '--'
                if field.startswith('posix'):
                    env['POSIXLY_CORRECT'] = '1'
                if field == 'posix-neighbor':
                    neighbor.touch(mode=0o400)
                    neighbor.chmod(0o400)
                with ExitStack() as stack:
                    sink = subprocess.PIPE
                    if field == 'open':
                        reader, sink = os.pipe()
                        stack.callback(os.close, sink)
                        os.close(reader)
                    result = subprocess.run(['bash', '-s', '--', field], input=actor.encode(), cwd=root,
                                            env=env, stdout=subprocess.PIPE, stderr=sink, timeout=5)
                if field.startswith('stat-'):
                    self.assertEqual(result.stderr, b'')
                if field == 'posix-neighbor':
                    self.assertEqual(stat.S_IMODE(neighbor.lstat().st_mode), 0o400)
                elif field == 'posix':
                    self.assertFalse(os.path.lexists(neighbor))
                if field == 'open':
                    blocked, = config.glob('gui.conf.??????')
                    self.assertTrue(blocked.is_dir())
                    self.assertEqual(stat.S_IMODE(blocked.stat().st_mode), 0o700)
                    self.assertEqual(set(config.iterdir()), {saved, blocked})
                else:
                    self.assertEqual(list(config.iterdir()), [saved])
                if field in ('none', 'posix', 'posix-neighbor'):
                    self.assertEqual((result.returncode, result.stdout), (0, b'returned 0\n'))
                    self.assertEqual(saved.read_bytes(), b'output_dir=' + os.fsencode(root) + b'\nprofile=audio\n')
                    self.assertEqual(stat.S_IMODE(saved.lstat().st_mode), 0o600)
                else:
                    refusal = f'refused {field}\n'.encode('ascii')
                    if field in ('chmod', 'mv'):
                        self.assertEqual(result.stderr, refusal)
                        refusal = b''
                    self.assertEqual((result.returncode, result.stdout), (1, refusal + b'returned 1\n'))
                    self.assertTrue(os.path.samestat(original, saved.lstat()))
                    self.assertEqual(saved.read_bytes(), b'profile=video\n')

    def test_settings_preserve_literal_values_and_reject_partial_input(self):
        source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
CONFIG_DIR=$PWD/config
CONFIG_FILE=$CONFIG_DIR/gui.conf
if [[ $1 == roundtrip ]]; then save_settings "$PWD/été=" audio || exit 81; fi
if [[ $1 == case-* ]]; then shopt -s nocasematch; fi
if [[ $1 == changed || $1 == truncated || $1 == overflow ]]; then
    response=1
    if [[ $1 == truncated ]]; then response=15; fi
    if [[ $1 == overflow ]]; then response=18446744073709551616; fi
    exec 3>&2
    stat() {
        [[ $# == 4 && $1 == -c && $2 == %s && $3 == -- && $4 == "$CONFIG_FILE" ]] || exit 82
        printf 'size\n' >&3
        printf '%s\n' "$response"
    }
fi
load_settings
printf '%s\0%s\0' "$LAST_OUTPUT_DIR" "$LAST_PROFILE"
'''
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            config = root / 'config'
            config.mkdir(mode=0o700)
            saved = config / 'gui.conf'
            for name in ('été', 'été='):
                (root / name).mkdir()
            target = bytes(root / 'été=')
            record = b'output_dir=' + target + b'\nprofile=audio\n'
            for name, payload, folder, profile in (
                ('roundtrip', b'', target, b'audio'),
                ('separator', b'profile=audio=\n', b'', b'video'),
                ('case-key', b'PROFILE=audio\n', b'', b'video'),
                ('case-value', b'profile=AUDIO\n', b'', b'video'),
                ('changed', b'profile=audio\n', b'', b'video'),
                ('truncated', b'profile=audio\n', b'', b'video'),
                ('overflow', b'profile=audio\n', b'', b'video'),
                ('nul', b'output_dir=ignored\nprofile=au\0dio', b'', b'video'),
                ('crlf', b'output_dir=a=b==\r\nprofile=audio-m4a\r\n', b'a=b==', b'audio'),
                ('trailing', b'profile=audio\n' + b'\n' * 128, b'', b'video'),
                ('boundary', b'\n' * 127 + b'profile=audio', b'', b'audio'),
            ):
                with self.subTest(case=name):
                    saved.write_bytes(payload)
                    result = subprocess.run(
                        ['bash', '-s', '--', name], input=actor.encode(), cwd=root,
                        capture_output=True, timeout=5, check=False,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(saved.read_bytes(), record if name == 'roundtrip' else payload)
                    injected = name in ('changed', 'truncated', 'overflow')
                    self.assertEqual(result.stderr, b'size\n' if injected else b'')
                    self.assertEqual(result.stdout, folder + b'\0' + profile + b'\0')

    def test_pruning_uses_only_exact_log_names_under_inherited_globbing(self):
        source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
STATE_DIR=$PWD/state
case $1 in
    casefold) shopt -s nocaseglob nocasematch ;;
    missing) shopt -s failglob ;;
    ignored) GLOBIGNORE='*' ;;
    ignored-no-dots) GLOBIGNORE='*'; shopt -u dotglob ;;
    literal) set -f ;;
    signal)
        trap 'handle_gui_signal 143' TERM
        stat() {
            if [[ $2 == '%d:%i:%u:%a:%Y' && $4 == "$STATE_DIR/download-fixture.log" &&
                ! -e injected ]]; then
                command stat "$@" || exit 83
                printf 'TERM\n' >injected || exit 84
                kill -TERM "$$" || exit 85
            else
                command stat "$@"
            fi
        } ;;
    *) exit 80 ;;
esac
case $1 in
    casefold) shopt -q nocaseglob && shopt -q nocasematch || exit 86 ;;
    missing) shopt -q failglob || exit 87 ;;
    ignored) test "$GLOBIGNORE" = '*' && shopt -q dotglob || exit 88 ;;
    ignored-no-dots) test "$GLOBIGNORE" = '*' && ! shopt -q dotglob || exit 90 ;;
    literal) [[ $- == *f* ]] || exit 89 ;;
esac
# GLOBIGNORE can enable dotglob before Bash refreshes BASHOPTS.
options=$(shopt -p)
state="$SHELLOPTS:${GLOBIGNORE-}"
prune_old_logs
after=$(shopt -p)
test "$options" = "$after" && test "$state" = "$SHELLOPTS:${GLOBIGNORE-}" || exit 81
printf 'pruned\n'
'''
        for mode in ('casefold', 'missing', 'ignored', 'ignored-no-dots', 'literal', 'signal'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as work:
                root = Path(work).resolve()
                state = root / 'state'
                state.mkdir(mode=0o700)
                foreign = ('DOWNLOAD-fixture.LOG', '.DOWNLOAD-20241220-114500-AbCd7812.LOG.PART')
                logs = ('download-fixture.log', 'download-next.log') if mode == 'signal' else ('download-fixture.log',)
                for name in (*logs, *foreign):
                    path = state / name
                    path.write_bytes(name.encode('ascii'))
                    path.chmod(0o600)
                    os.utime(path, (1_600_000_000, 1_600_000_000))
                result = subprocess.run(
                    ['bash', '-s', '--', mode], input=actor.encode(), cwd=root,
                    capture_output=True, timeout=5, check=False,
                )
                if mode == 'signal':
                    self.assertEqual((root / 'injected').read_bytes(), b'TERM\n')
                    self.assertEqual(result.returncode, 143, result.stderr)
                    self.assertEqual(result.stdout, b'')
                    foreign = (*logs, *foreign)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout, b'pruned\n')
                self.assertEqual({p.name: p.read_bytes() for p in state.iterdir()},
                                 {name: name.encode('ascii') for name in foreign})

    def test_pruning_reports_each_refusal_without_replaying_private_names(self):
        source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
STATE_DIR=$PWD/state
# Fix filename ordering so each refusal must report its own reason.
unset GLOBSORT
stat() {
    if [[ $# == 4 && $2 == '%d:%i:%u:%a:%Y' ]]; then
        if [[ $4 == "$STATE_DIR/download-replaced-"* && -e seen_once ]]; then
            command mv -- replacement "$4" || exit 82
        elif [[ $4 == "$STATE_DIR/download-replaced-"* ]]; then
            : >seen_once || exit 83
        fi
    fi
    command stat "$@"
}
rm() {
    [[ $# == 3 && $1 == -f && $2 == -- && $3 == "$STATE_DIR/download-expired-"* ]] || exit 84
    printf 'rm reached\n' || exit 85
    printf 'removal refused for %s\n' "$3" >&2
    return 1
}
prune_old_logs
printf 'continued\n'
'''
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            state = root / 'state'
            state.mkdir(mode=0o700)
            names = {case: f'download-{case}-private\nname.log' for case in ('ambiguous', 'timestamp', 'replaced', 'expired')}
            for case, name in names.items():
                path = state / name
                path.write_bytes(b'old')
                path.chmod(0o640 if case == 'ambiguous' else 0o600)
                epoch = -1 if case == 'timestamp' else 1_600_000_000
                os.utime(path, (epoch, epoch))
            replacement = root / 'replacement'
            replacement.write_bytes(b'new')
            replacement.chmod(0o600)
            os.utime(replacement, (1_600_000_000, 1_600_000_000))
            previous = (state / names['replaced']).stat()
            current = replacement.stat()
            self.assertNotEqual(previous.st_ino, current.st_ino)
            self.assertEqual((previous.st_mode, previous.st_mtime_ns), (current.st_mode, current.st_mtime_ns))
            result = subprocess.run(['bash', '-s'], input=actor.encode(), cwd=root,
                                    capture_output=True, timeout=5, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, b'rm reached\ncontinued\n')
            self.assertEqual({p.name: p.read_bytes() for p in state.iterdir()},
                             {name: b'new' if case == 'replaced' else b'old' for case, name in names.items()})
            self.assertEqual(result.stderr, (
                b'Warning: preserving an ambiguous retained log.\n'
                b'Warning: unable to remove expired log.\n'
                b'Warning: preserving a replaced retained log.\n'
                b'Warning: invalid timestamp for retained log.\n'
            ))

    def test_private_directory_checks_require_each_metadata_read(self):
        actor = r'''
stat() {
    case $2 in
        %u) printf '0\n' ;;
        %u:%a)
            if [[ $scenario == extra && $reads == 1 ]]; then
                printf '0:755\nextra\n'
            else
                printf '0:755\n'
            fi
            ;;
        *) exit 82 ;;
    esac
}
read() {
    ((reads += 1))
    if [[ $scenario == lost && $reads == 2 ]]; then
        printf 'lost\n'
        return 1
    fi
    builtin read "$@"
}
for scenario in normal lost extra; do
    reads=0
    status=0
    private_directory_chain_is_safe "$PWD" || status=$?
    printf '%s %s %s\n' "$scenario" "$status" "$reads"
done
'''
        with tempfile.TemporaryDirectory() as work:
            depth = len(Path(work).resolve().parts)
            for name in ('download-video.sh', 'download-video-gui.sh'):
                with self.subTest(script=name):
                    source = (PROJECT / name).read_text(encoding='utf-8')
                    self.assertTrue(source.endswith('main "$@"\n'))
                    result = subprocess.run(['bash', '-s'], cwd=work, text=True, capture_output=True,
                                            input=source.removesuffix('main "$@"\n') + actor, timeout=5)
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (0, f'normal 0 {depth}\nlost\nlost 1 2\nextra 1 2\n', ''))

    def test_final_probe_consumes_a_complete_summary_only(self):
        source = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
probe_media_summary() { printf -v "$1" '%s' "$payload"; }
read() {
    builtin read "$@" || exit 81
    if [[ $scenario == failed ]]; then
        printf 'failed\n'
        return 1
    fi
}
validate_media_tail_consistency() { printf 'tail %s %s\n' "$3" "$4"; }
for scenario in known unknown zero limit failed short extra broken overflow early negative; do
    case $scenario in
        known|failed) payload='true true -250000 4000000' ;;
        unknown) payload='true true - -' ;;
        zero) payload='true true 0 0' ;;
        early) payload='true true -9000000000000000001 0' ;;
        negative) payload='true true 0 -1' ;;
        limit) payload='true true -9000000000000000000 9000000000000000000' ;;
        overflow) payload='true true 0 9000000000000000001' ;;
        broken) payload='true true 0 09' ;;
        short) payload='true true' ;;
        extra) payload=$'true true 0 4000000\nunexpected' ;;
    esac
    set +e
    validate_final_media_file sample video
    status=$?
    set -e
    printf '%s %s %s\n' "$scenario" "$status" "$FINAL_MEDIA_VALIDATION_REASON"
done
'''
        with tempfile.TemporaryDirectory() as work:
            sample = Path(work) / 'sample'
            sample.write_bytes(b'media')
            result = subprocess.run(['bash', '-s'], input=actor, text=True, capture_output=True, cwd=work, timeout=5)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, (
                'tail -250000 4000000\nknown 0 ok\ntail - -\nunknown 0 ok\ntail 0 0\nzero 0 ok\n'
                'tail -9000000000000000000 9000000000000000000\nlimit 0 ok\nfailed\n'
                'failed 1 probe-error\nshort 1 probe-error\nextra 1 probe-error\n'
                'broken 1 probe-error\noverflow 1 probe-error\nearly 1 probe-error\nnegative 1 probe-error\n'
            ), ''))
            self.assertEqual(sample.read_bytes(), b'media')

    def test_validation_and_local_sharing_preserve_child_only_interruptions(self):
        """A child can be the sole signal recipient while the engine is still running."""
        source = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
stage=$1 target=$2 number=$3 source_identity=$4 ordinary_status=$5
PRIVATE_ARIA2_METADATA=$PWD
PRIVATE_ARIA2_HELPER=publication
RESOURCE_STATE_FILE=state
PROCESS_SUPERVISOR=supervisor
ARTE_MEDIA_HELPER=media
MACHINE_PROGRESS=false MODE=video PATH_RECORD_FD_PATH=record
trap 'exit 81' HUP INT TERM
trap cleanup EXIT
printf '%s\n' "$PWD/clip.mp4" >record
if [[ $stage == final ]]; then
    RESULT_FILE_PARENT=$PWD RESULT_FILE=$PWD/result
    get_path_identity RESULT_FILE_PARENT_IDENTITY "$PWD" directory || exit 95
    PATH_RECORD_TMP=$PWD/record
    open_private_path_record "$PATH_RECORD_TMP" || exit 96
fi
if [[ $target == missing-identity ]]; then
    exec 3>&1
    stat() {
        if [[ ${!#} == "$PWD/clip.mp4" ]]; then
            printf 'identity refused\n' >&3
            return 1
        fi
        command stat "$@"
    }
fi
probe_duration_microseconds() { printf -v "$1" '%s' 1000000; }
capture_media_probe() { PROBE_OUTPUT_FILE=audio-probe; }
publish_hls_remux_result() { exit 82; }
run_supervised_command() {
    DOWNLOAD_STATUS=0
    if [[ $1 == ffmpeg ]]; then
        [[ $stage == remux && ${!#} == "$HLS_REMUX_TMP" ]] || exit 83
        printf 'remux' >"$HLS_REMUX_TMP"
        return
    fi
    # Keep the supervisor's status channel separate from its own return value.
    [[ $1 == python3 && $4 == supervisor && $9 == -- && ${10} == python3 && ${14} == probe ]] || exit 84
    shift 9
    "$@" || DOWNLOAD_STATUS=$?
    return 0
}
python3() {
    local status=0
    [[ $1 == -I && $2 == -B ]] || exit 85
    case $3:$4 in
        media:probe | media:validate)
            if [[ $stage == remux && ${10} == "$PWD/arte-probe-source.json" ]]; then
                return 0
            fi
            [[ ${10} == "$PWD/arte-probe-$stage.json" ]] || exit 86
            if [[ $target == share-media || $target == missing-identity ]]; then
                printf '%s ok\n' "$4"
                return 0
            fi
            if [[ $target == validate && $4 == probe ]]; then return 0; fi
            ;;
        media:remux-arguments)
            [[ $stage == remux ]] || exit 87
            printf 'argc=1\0-map\0'
            return
            ;;
        media:check-audio) [[ $5 == --probe && $6 == audio-probe ]] || exit 88 ;;
        publication:share-media)
            [[ $stage == final && $target == share-media && $# == 10 &&
                $5 == --source && $6 == "$PWD/clip.mp4" && $7 == --source-identity &&
                $8 == "$source_identity" && $9 == --state && ${10} == state ]] || exit 94
            ;;
        *) exit 89 ;;
    esac
    [[ $4 == "$target" ]] || exit 90
    command python3 -I -B -c '
import signal
import sys
number = int(sys.argv[1])
print("inject", number, flush=True)
if not number:
    raise SystemExit(int(sys.argv[2]))
signal.signal(number, signal.SIG_DFL)
signal.raise_signal(number)
raise SystemExit(91)
' "$number" "$ordinary_status" || status=$?
    [[ $SHUTDOWN_REQUESTED == false && -z $REQUESTED_EXIT_STATUS ]] || exit 92
    printf '%s %s\n' "$4" "$status"
    return "$status"
}
if [[ $stage == audio ]]; then
    ARTE_AUDIO_ONLY=true MODE=audio
else
    ARTE_ENABLED=true
fi
case $stage in
    source | remux) remux_hls_result ;;
    final | audio) validate_and_publish_result ;;
esac
exit 93
'''
        actor_bytes = actor.encode('utf-8')
        for stage, targets in (
            ('source', ('probe', 'validate')),
            ('remux', ('probe', 'validate')),
            ('final', ('probe', 'validate', 'share-media', 'missing-identity')),
            ('audio', ('check-audio',)),
        ):
            for target in targets:
                outcomes = (0,) if target == 'missing-identity' else (signal.SIGHUP, signal.SIGINT, signal.SIGTERM, 0)
                cases = [(number, 23) for number in outcomes]
                if stage in ('source', 'remux') and target == 'probe':
                    cases.extend((0, status) for status in (65, 124, 137))
                for number, ordinary_status in cases:
                    child = 128 + number if number else ordinary_status
                    with self.subTest(stage=stage, target=target, child=child), tempfile.TemporaryDirectory() as work:
                        root = Path(work)
                        clip = root / 'clip.mp4'
                        clip.write_bytes(b'original')
                        info = clip.stat()
                        result = subprocess.run(
                            ['bash', '-s', '--', stage, target, str(int(number)),
                             f'{info.st_dev}:{info.st_ino}', str(ordinary_status)],
                            cwd=root, input=actor_bytes, capture_output=True, timeout=5,
                        )
                        marker = f'inject {int(number)}\n{target} {child}\n'.encode('ascii')
                        if target == 'share-media':
                            marker = b'probe ok\nvalidate ok\n' + marker
                        elif target == 'missing-identity':
                            marker = b'identity refused\nprobe ok\nvalidate ok\n'
                        self.assertEqual(result.stdout, marker, result.stderr)
                        refusal = 73 if target in ('share-media', 'missing-identity') else 65
                        self.assertEqual(result.returncode, child if number else refusal, result.stderr)
                        if stage in ('source', 'remux') and target == 'probe' and not number:
                            stopped = b'[MEDIA_VALIDATION] Track verification stopped.'
                            self.assertNotIn(b'does not match the selected tracks', result.stderr)
                            if child in (124, 137):
                                self.assertIn(stopped, result.stderr)
                                self.assertNotIn(b'could not be verified in', result.stderr)
                            else:
                                self.assertNotIn(stopped, result.stderr)
                                media = b'the assembled media' if stage == 'source' else b'the MKV'
                                self.assertIn(b'The selected tracks could not be verified in ' + media, result.stderr)
                        if refusal == 73 and not number:
                            self.assertIn(b'unable to confirm the final local media for read access', result.stderr)
                        self.assertEqual(clip.read_bytes(), b'original')
                        retained = {'clip.mp4'} if stage == 'final' else {'clip.mp4', 'record'}
                        if stage == 'remux':
                            retained.add('arte-remux-arguments')
                        self.assertEqual(set(os.listdir(root)), retained)

    def test_log_pruning_preserves_uncertain_metadata(self):
        source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
STATE_DIR=$PWD
target=$1
# Fail once after producing valid output, even for an already canonical path.
stat() {
    command stat "$@" || return
    if [[ $target == state_stat && $2 == '%d:%i:%u:%a' && $4 == "$STATE_DIR" && ! -e injected ]]; then
        : > injected
        return 1
    fi
}
read() {
    builtin read "$@" || exit 81
    if [[ $2 == "$target" && ! -e injected ]]; then
        : > injected
        return 1
    fi
}
prune_old_logs
printf 'continued\n'
'''
        for field, warning in (
            ('state_stat', 'Warning: refusing to prune an untrusted state directory.\n'),
            ('file_device', 'Warning: preserving an ambiguous retained log.\n'),
            ('normal', ''),
        ):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as work:
                log = Path(work) / 'download-old.log'
                log.write_bytes(b'old log')
                log.chmod(0o600)
                os.utime(log, (1, 1))
                result = subprocess.run(['bash', '-s', '--', field], input=actor, text=True, capture_output=True,
                                        cwd=work, timeout=5)
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                self.assertEqual((result.stdout, result.stderr), ('continued\n', warning))
                self.assertEqual((Path(work) / 'injected').is_file(), field != 'normal')
                if field == 'normal':
                    self.assertFalse(log.exists())
                else:
                    self.assertTrue(log.is_file())
                    self.assertEqual(log.read_bytes(), b'old log')

    def test_gui_private_roots_do_not_select_a_sibling(self):
        source = (PROJECT / 'download-video-gui.sh').read_bytes()
        self.assertTrue(source.endswith(b'main "$@"\n'))
        actor = source.removesuffix(b'main "$@"\n') + b'''original=$LC_ALL
initialize_gui_paths
[[ $LC_ALL == "$original" ]] || exit 81
printf '%s\\n' "$CONFIG_DIR" "$STATE_DIR"
'''
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            home = root / 'home'
            home.mkdir(mode=0o700)
            app = 'yt-dlp-aria2-downloader'
            alias = root / 'alias'
            for suffix in ('', '\n', '\r', '\nnext', '\u0085'):
                target = root / ('dossier été Å %' + suffix)
                target.mkdir(mode=0o700)
                alias.unlink(missing_ok=True)
                alias.symlink_to(target)
                fallback = bool(suffix)
                config = home / '.config' if fallback else target
                state = home / '.local/state' if fallback else target
                expected = os.fsencode(config / app) + b'\n' + os.fsencode(state / app) + b'\n'
                for locale in ('C', 'C.UTF-8'):
                    with self.subTest(suffix=suffix, locale=locale):
                        env = dict(os.environ, HOME=str(home), LC_ALL=locale,
                                   XDG_CONFIG_HOME=str(alias), XDG_STATE_HOME=str(alias))
                        result = subprocess.run(['bash', '-s'], input=actor, cwd=root, env=env,
                                                capture_output=True, timeout=5)
                        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, b''))

    def test_gui_runtime_checks_the_same_controls_in_both_locales(self):
        source = (PROJECT / 'download-video-gui.sh').read_bytes()
        self.assertTrue(source.endswith(b'main "$@"\n'))
        actor = source.removesuffix(b'main "$@"\n') + b'''SCRIPT_DIR=$1
original=$LC_ALL
if resolve_runtime_tmpdir RUNTIME_TMPDIR; then
    printf '%s\\n' "$RUNTIME_TMPDIR"
else
    printf 'refused\\n'
fi
[[ $LC_ALL == "$original" ]] || exit 81
'''
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            # A user import directory must not change the private allocator.
            shadow = root / 'user-modules'
            shadow.mkdir()
            (shadow / 'json.py').write_text("raise ImportError('shadow json fixture')\n", encoding='ascii')
            for suffix in ('', '\u0085'):
                target = root / ('dossier été Å %' + suffix)
                target.mkdir(mode=0o700)
                leaf = target / f'yt-dlp-aria2-downloader-{os.geteuid()}'
                expected = b'refused\n' if suffix else os.fsencode(leaf) + b'\n'
                for locale in ('C', 'C.UTF-8'):
                    with self.subTest(suffix=suffix, locale=locale):
                        env = dict(os.environ, XDG_RUNTIME_DIR=str(target), LC_ALL=locale, PYTHONPATH=str(shadow))
                        result = subprocess.run(['bash', '-s', '--', str(PROJECT)], input=actor,
                                                cwd=root, env=env, capture_output=True, timeout=5)
                        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, b''))
                        self.assertTrue(leaf.is_dir())

    def test_gui_runtime_requires_one_complete_allocator_record(self):
        source = (PROJECT / 'download-video-gui.sh').read_bytes()
        self.assertTrue(source.endswith(b'main "$@"\n'))
        actor = source.removesuffix(b'main "$@"\n') + rb'''SCRIPT_DIR=$1
code=$2
original=$LC_ALL
python3() {
    [[ $# == 4 && $1 == -I && $2 == -B && $3 == "$SCRIPT_DIR/private-aria2-plan.py" && $4 == private-root ]] || return 92
    printf 'allocator\n' >&2
    cat -- response || return 93
    return "$code"
}
RUNTIME_TMPDIR=unchanged
status=0
resolve_runtime_tmpdir RUNTIME_TMPDIR || status=$?
[[ $LC_ALL == "$original" ]] || exit 81
printf '%s' "$RUNTIME_TMPDIR"
exit "$status"
'''
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            ordinary = b'/private path/%/\xff'
            prefix = b'/' + 'é'.encode('utf-8') * 32766
            self.assertEqual(len(prefix), 65533)
            for label, payload, code, valid in (
                ('one', ordinary + b'\n', 0, True), ('missing-lf', ordinary, 0, False),
                ('extra-lf', ordinary + b'\n\n', 0, False), ('nul', b'/pri\0vate path/%/\xff\n', 0, False),
                ('second', ordinary + b'\n/other\n', 0, False), ('failed', ordinary + b'\n', 73, False),
                ('empty', b'', 0, False), ('limit', b'/' + b'a' * 65534 + b'\n', 0, False),
                ('last-byte', prefix + b'a\n', 0, True), ('multibyte-limit', prefix + b'aa\n', 0, False),
            ):
                (root / 'response').write_bytes(payload)
                for locale in ('C', 'C.UTF-8'):
                    with self.subTest(case=label, locale=locale):
                        result = subprocess.run(['bash', '-s', '--', str(PROJECT), str(code)], input=actor,
                                                env=dict(os.environ, LC_ALL=locale), cwd=root,
                                                capture_output=True, timeout=5, check=False)
                        self.assertEqual(result.stderr.count(b'allocator\n'), 1)
                        self.assertEqual(result.returncode, 0 if valid else 1)
                        self.assertEqual(result.stdout, payload[:-1] if valid else b'unchanged')
                        self.assertEqual(result.stderr, b'allocator\n')

    def test_completion_never_substitutes_another_media_path(self):
        actions = {
            'download-video.sh': r'''
OUTPUT_DIR=$PWD
PATH_RECORD_FD_PATH=$PWD/receipt
DOWNLOAD_STATUS=0
YOUTUBE_HLS_FIREFOX=true
remux_hls_result() { printf 'remux %s\n' "$(<"$PATH_RECORD_FD_PATH")"; exit 0; }
finalize_download
exit 81
''',
            'download-video-gui.sh': r'''
OUTPUT_DIR=$PWD
RESULT_FILE=$PWD/receipt
WORKER_STATUS=0
show_success_dialog() { printf 'success %s\n' "$1"; }
show_error_with_log() {
    [[ $1 == 'Download failed' && $2 == *'final media file could not be confirmed'* ]] || exit 82
    printf 'unconfirmed\n'
}
handle_worker_result
''',
            'progress-monitor.sh': r'''
initialize_progress_inputs receipt "$$" "$PWD/receipt" video "$PWD"
display_percent=37
report_progress_completion
''',
        }
        with tempfile.TemporaryDirectory() as work, ExitStack() as opened:
            parent = Path(work).resolve()
            root = parent / 'Films été'
            other = parent / 'films été'
            root.mkdir()
            other.mkdir()
            outside = other / 'film été.ts'
            outside.write_bytes(b'outside')
            receipt = root / 'receipt'
            ordinary = root / 'film été.ts'
            ordinary.write_bytes(b'other')
            for name in ('film été.ts\n', 'film été.ts\r'):
                (root / name).write_bytes(b'different')
            (root / 'safe').symlink_to('.')
            (root / 'nested\nfolder').mkdir()
            (root / 'nested\nfolder' / 'film.ts').write_bytes(b'nested')
            (root / 'alias').symlink_to('nested\nfolder')
            self.assertTrue((root / 'alias' / 'film.ts').is_file())
            self.assertTrue((root / 'safe' / ordinary.name).samefile(ordinary))
            self.assertFalse(outside.samefile(ordinary))
            originals = {ordinary: b'other', outside: b'outside', root / 'film été.ts\n': b'different',
                         root / 'film été.ts\r': b'different', root / 'nested\nfolder/film.ts': b'nested'}
            handles = {path: opened.enter_context(path.open('rb')) for path in originals}
            media = os.fsencode(ordinary)
            accepted = {
                'download-video.sh': b'remux ' + media + b'\n',
                'download-video-gui.sh': b'success ' + media + b'\n',
                'progress-monitor.sh': b'99\n# Verifying the final media file...\n100\n# Download complete.\n',
            }
            refused = {
                'download-video.sh': (1, b'', b'Error: yt-dlp did not report a valid final media path '
                                            b'inside the destination directory.\n'),
                'download-video-gui.sh': (1, b'unconfirmed\n', b''),
                'progress-monitor.sh': (0, b'37\n# Download ended before the final file was confirmed.\n', b''),
            }
            cases = {
                'ordinary': (media + b'\n', True),
                'safe-parent': (os.fsencode(root / 'safe' / ordinary.name) + b'\n', True),
                'newline-parent': (os.fsencode(root / 'alias/film.ts') + b'\n', False),
                'case-different-sibling': (os.fsencode(outside) + b'\n', False),
                'nul-in-path': (media[:-3] + b'\0' + media[-3:] + b'\n', False),
                'last-nonempty': (b'unused\n' + media + b'\n\n', True),
                'unterminated': (media, True),
                'fault-after-lf': (media + b'\n', False),
                'fault-with-path': (media, False),
            }
            # Keep all bytes and replace only the terminal status of the
            # actual receipt read. A size check alone cannot detect this.
            failed_read = br'''
read() {
    local code=0
    builtin read "$@" || code=$?
    if [[ $code == 1 && /dev/stdin -ef "$PWD/receipt" ]]; then
        printf 'receipt fault\n' >&2 || exit 84
        return 74
    fi
    return "$code"
}
'''
            links = {root / 'safe': '.', root / 'alias': 'nested\nfolder'}
            for index, suffix in enumerate(('', '\n', '\r')):
                link = root / f'reported-{index}.ts'
                link.symlink_to(ordinary.name + suffix)
                links[link] = ordinary.name + suffix
                self.assertTrue(link.is_file())
                cases[f'final-link-{index}'] = (os.fsencode(link) + b'\n', False)
            folded = {'case-different-sibling', 'nul-in-path', 'last-nonempty', 'unterminated'}
            self.assertTrue(folded <= cases.keys())
            for script, action in actions.items():
                source = (PROJECT / script).read_bytes()
                self.assertTrue(source.endswith(b'main "$@"\n'))
                for case, (record, valid) in cases.items():
                    with self.subTest(script=script, case=case):
                        receipt.write_bytes(record)
                        options = ['-O', 'nocasematch'] if case in folded else []
                        guard = b'shopt -q nocasematch || exit 83\n' if case in folded else b''
                        if case.startswith('fault-'):
                            guard += failed_read
                        actor = source.removesuffix(b'main "$@"\n') + guard + action.encode()
                        for link, target in links.items():
                            self.assertEqual(os.readlink(link), target)
                        result = subprocess.run(['bash', *options, '-s'], input=actor, cwd=root,
                                                env=dict(os.environ, LC_ALL='C.UTF-8' if options else 'C'),
                                                capture_output=True, timeout=5)
                        expected = (0, accepted[script], b'') if valid else refused[script]
                        if case.startswith('fault-'):
                            expected = (*expected[:2], b'receipt fault\n' + expected[2])
                        self.assertEqual((result.returncode, result.stdout, result.stderr), expected)
                        if script == 'download-video-gui.sh' and case.startswith('fault-'):
                            # A receipt diagnostic may lose its reader. The GUI
                            # still owns the error dialog and must survive it.
                            reader, writer = os.pipe()
                            opened.callback(os.close, writer)
                            os.close(reader)
                            result = subprocess.run(['bash', *options, '-s'], input=actor, cwd=root,
                                                    env=dict(os.environ, LC_ALL='C'),
                                                    stdout=subprocess.PIPE, stderr=writer, timeout=5)
                            self.assertEqual((result.returncode, result.stdout), expected[:2])
                        for link, target in links.items():
                            self.assertEqual(os.readlink(link), target)
                        normalized = valid and script == 'download-video.sh'
                        self.assertEqual(receipt.read_bytes(), media + b'\n' if normalized else record)
                        for path, handle in handles.items():
                            self.assertTrue(os.path.samestat(os.fstat(handle.fileno()), path.lstat()))
                            self.assertEqual(path.read_bytes(), originals[path])

    def test_completion_requires_successful_path_resolution(self):
        source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
OUTPUT_DIR=$PWD
RESULT_FILE=$PWD/result
WORKER_STATUS=0
probe_status=$1
exec 3>&1
realpath() {
    [[ $# == 3 && $1 == -e && $2 == -- && $3 == "$PWD/video.mkv" ]] || return 81
    printf '%s' "$PWD/video" || return 82
    if [[ $probe_status != 74 ]]; then
        printf '.mkv\n' || return 83
    fi
    printf 'resolution %s\n' "$probe_status" >&3
    return "$probe_status"
}
show_success_dialog() { printf 'success %s\n' "$1"; }
show_error_with_log() {
    [[ $1 == 'Download failed' && $2 == *'final media file could not be confirmed'* ]] || exit 84
    printf 'unconfirmed\n'
}
handle_worker_result
'''
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            media = root / 'video.mkv'
            media.write_bytes(b'media')
            # A partial response can itself identify an unrelated, existing file.
            prefix = root / 'video'
            prefix.write_bytes(b'other')
            (root / 'result').write_bytes(os.fsencode(media) + b'\n')
            for code in (0, 37, 74):
                with self.subTest(code=code):
                    result = subprocess.run(['bash', '-s', '--', str(code)], cwd=root, input=actor.encode('utf-8'),
                                            capture_output=True, timeout=10, check=False)
                    action = b'success ' + os.fsencode(media) + b'\n' if code == 0 else b'unconfirmed\n'
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (int(code != 0), f'resolution {code}\n'.encode('ascii') + action, b''))
                    self.assertEqual((media.read_bytes(), prefix.read_bytes()), (b'media', b'other'))

    def test_dialog_setup_failure_is_not_cancel(self):
        """Only an executed dialog may supply Cancel, even after file admission."""
        actor = gui_dialog_functions() + r'''
RUNTIME_TMPDIR=$PWD
stage=$1
mode=$2
PROGRESS_PIPE=$PWD/channel PROGRESS_MONITOR=$PWD/monitor PROGRESS_PROFILE=video
PROGRESS_DIALOG_ERROR_FILE=$PWD/dialog.err PROGRESS_MONITOR_ERROR_FILE=$PWD/monitor.err
OUTPUT_DIR=$PWD RESULT_FILE=$PWD/result ARTE_CATALOG_FILE=$PWD/catalogue
ZENITY_COMMAND=(bash -c 'printf "%s\n" "$BASHPID" >opened || exit 81; exit 1' mock)
if [[ $mode == refused ]]; then
    if [[ $stage == capture ]]; then
        begin_signal_registration() {
            SIGNAL_REGISTRATION_ACTIVE=true
            if [[ -f $ZENITY_CAPTURE_DIR/stderr ]]; then
                mv "$ZENITY_CAPTURE_DIR/stderr" "$ZENITY_CAPTURE_DIR/initial" || exit 82
                mkdir "$ZENITY_CAPTURE_DIR/stderr" || exit 83
                printf 'refused\n'
            fi
        }
    else
        mkdir "$PROGRESS_DIALOG_ERROR_FILE" || exit 84
        printf 'refused\n'
    fi
fi
wait() {
    local code=0
    builtin wait "$@" || code=$?
    if [[ -n $ZENITY_PID && $1 == "$ZENITY_PID" ]]; then
        printf '%s %s\n' "$1" "$code" >>collected || exit 85
    fi
    return "$code"
}
wait_for_worker_exit() { return 0; }
stop_worker() { return 0; }
append_session_diagnostic() { :; }
show_error_with_log() { printf 'failure %s\n' "$2"; }
case $stage in
    capture)
        run_zenity_capture answer --entry
        [[ -z $answer && -z $ZENITY_CAPTURE_DIR ]] || exit 86
        printf 'capture %s\n' "$ZENITY_STATUS"
        ;;
    analysis) wait_for_arte_catalogue ;;
    progress)
        run_zenity_capture() { printf 'info\n'; }
        run_progress_dialog
        ;;
esac
'''
        for stage, cancelled, failed in (
            ('capture', b'capture 1\n', b'capture 70\n'),
            ('analysis', b'', b'failure The track analysis dialog failed.\n'),
            ('progress', b'info\n', b'failure The progress dialog exited with status 70. '
                                    b'Check the destination folder before retrying. The file may already be there.\n'),
        ):
            for mode, posix in (('cancel', False), ('refused', False), ('cancel', True), ('refused', True)):
                with (self.subTest(stage=stage, mode=mode, posix=posix),
                      tempfile.TemporaryDirectory() as work):
                    root = Path(work)
                    (root / 'catalogue').touch()
                    (root / 'monitor').write_bytes(b'exit 0\n')
                    os.mkfifo(root / 'channel', 0o600)
                    env = os.environ.copy()
                    if posix:
                        env['POSIXLY_CORRECT'] = '1'
                    else:
                        env.pop('POSIXLY_CORRECT', None)
                    result = subprocess.run(['bash', '-s', '--', stage, mode], input=actor.encode(),
                                            cwd=work, env=env, capture_output=True, timeout=10)
                    pid, code = (root / 'collected').read_bytes().split()
                    self.assertRegex(pid, rb'^[1-9][0-9]*$')
                    opened = root / 'opened'
                    if mode == 'cancel':
                        self.assertEqual(opened.read_bytes(), pid + b'\n')
                        self.assertEqual(code, b'1')
                        expected = (0 if stage == 'capture' else 130, cancelled, b'')
                    else:
                        self.assertFalse(os.path.lexists(opened))
                        self.assertEqual(code, b'70')
                        expected = (0 if stage == 'capture' else 1, b'refused\n' + failed, b'')
                    self.assertEqual((result.returncode, result.stdout, result.stderr), expected)

    def test_progress_channel_refusal_precedes_launch(self):
        """A missing writer must never strand a reader opening the progress FIFO."""
        gui = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(gui.endswith('main "$@"\n'))
        actor = gui.removesuffix('main "$@"\n') + r'''
PROGRESS_PIPE=$PWD/$1 PROGRESS_MONITOR=/dev/null PROGRESS_PROFILE=video
PROGRESS_DIALOG_ERROR_FILE=$PWD/dialog.err PROGRESS_MONITOR_ERROR_FILE=$PWD/monitor.err
LOG_FILE=$PWD/log RESULT_FILE=$PWD/result OUTPUT_DIR=$PWD WORKER_PID=synthetic
exec_zenity() { return 81; }
stop_worker() {
    [[ $SIGNAL_REGISTRATION_ACTIVE == false && $WORKER_PID == synthetic ]] || exit 86
    printf 'stop\n'
    if [[ $PROGRESS_PIPE == "$PWD/regular" ]]; then
        trap '[[ $WORKER_PID == synthetic && -z $WAITED_WORKER_STATUS ]] || exit 87; printf "retained\n"' EXIT
        return 1
    fi
    WORKER_PID=''
    WAITED_WORKER_STATUS=143
}
show_error() {
    [[ $# == 1 && -z ${!-} && -z $ZENITY_PID && -z $PROGRESS_MONITOR_PID && -z $PROGRESS_CHANNEL_FD &&
        $SIGNAL_REGISTRATION_ACTIVE == false && -z $WORKER_PID && $WAITED_WORKER_STATUS == 143 ]] || exit 82
    printf '%s\n' "$1"
}
wait() {
    # Rescue the old blocking wait. Collect the refused writer before
    # allowing the fixture's reader to open, then collect that child too.
    local writer=0 reader=0
    builtin wait "$PROGRESS_MONITOR_PID" || writer=$?
    if [[ -p $PROGRESS_PIPE ]]; then
        chmod 600 -- "$PROGRESS_PIPE" && exec {rescue}<>"$PROGRESS_PIPE" || exit 83
    fi
    builtin wait "$ZENITY_PID" || reader=$?
    printf 'unexpected wait (writer %s, reader %s)\n' "$writer" "$reader"
    exit 84
}
run_progress_dialog
exit 85
'''
        channels = ['absent/channel', 'absent', 'regular', 'link']
        if os.geteuid() != 0:
            channels.extend(('readonly', 'readonly-posix'))
        for channel in channels:
            with self.subTest(channel=channel), tempfile.TemporaryDirectory() as work:
                path = Path(work) / channel
                if channel == 'regular':
                    path.write_bytes(b'preserve')
                if channel == 'link':
                    os.mkfifo(path.with_name('fifo'), 0o600)
                    path.symlink_to('fifo')
                if channel in ('readonly', 'readonly-posix'):
                    os.mkfifo(path, 0o400)
                    os.close(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
                    with self.assertRaises(PermissionError):
                        os.close(os.open(path, os.O_RDWR | os.O_NONBLOCK))
                env = dict(os.environ, POSIXLY_CORRECT='1') if channel == 'readonly-posix' else None
                result = subprocess.run(['bash', '-s', '--', channel], cwd=work, input=actor.encode(),
                                        env=env, capture_output=True, timeout=10, check=False)
                if channel == 'regular':
                    self.assertEqual(path.read_bytes(), b'preserve')
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (1, b'stop\nretained\n',
                                      b'Error: unable to open the progress channel. Worker shutdown is unconfirmed.\n'))
                else:
                    if channel.startswith('absent'):
                        self.assertFalse(os.path.lexists(path))
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (1, b'stop\nUnable to open the progress channel.\n', b''))

    def test_gui_reaps_both_children_without_changing_errexit(self):
        """Reaping must leave errexit off when the caller disabled it."""
        source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
wait() {
    local code=0 completed=''
    builtin wait -p completed "$@" || code=$?
    [[ -n ${completed:-} && $completed == "$1" ]] || exit 83
    printf '%s\n' "$code"
    return "$code"
}
set +e
(exit 141) &
ZENITY_PID=$!
(exit 7) &
PROGRESS_MONITOR_PID=$!
reap_gui_children
[[ $? == 0 && -z $ZENITY_PID && -z $PROGRESS_MONITOR_PID ]] || exit 81
[[ $- != *e* ]] || exit 82
'''
        result = subprocess.run(['bash', '-s'], input=actor.encode(), capture_output=True, timeout=5)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b'141\n7\n', b''))

    def test_completed_dialog_requires_monitor_exit(self):
        """FIFO EOF does not prove that the producer exited or report its status."""
        source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
source "$1"
outcome=$2
stop_status=$3
dialog_pauses=0
WORKER_PID=900001 WORKER_PID_START_TIME=12345
PROGRESS_PIPE=$PWD/progress PROGRESS_MONITOR=$PWD/monitor PROGRESS_PROFILE=video
PROGRESS_DIALOG_ERROR_FILE=$PWD/dialog.err PROGRESS_MONITOR_ERROR_FILE=$PWD/monitor.err
LOG_FILE=$PWD/log OUTPUT_DIR=$PWD RESULT_FILE=$PWD/result
exec_zenity() {
    local line=''
    IFS= read -r line && [[ $line == 100 ]] || exit 81
    if IFS= read -r line || [[ -n $line ]]; then exit 82; fi
    printf 'dialog\n' >dialog || exit 83
    if [[ ${outcome} == 0 ]]; then printf 'dialog diagnostic\n' >&2 || exit 90; fi
}
sleep() {
    # Release healthy producers only after the dialog has been collected
    # and the first post-dialog probe has observed the live monitor.
    if [[ ${outcome} == pause-failed ]]; then
        # Count only the dialog's retries. Keep both shutdown timers intact.
        if [[ ${FUNCNAME[1]-} == run_progress_dialog ]]; then
            printf 'pause\n'
            ((dialog_pauses += 1))
            if ((dialog_pauses == 1)); then return 37; fi
        fi
    elif [[ ${outcome} != stalled && ! -e released ]]; then
        [[ -z $ZENITY_PID && -n $PROGRESS_MONITOR_PID && -f dialog ]] || exit 84
        printf '%s\n' "$outcome" 1<>gate || exit 88
        printf 'released\n' >released || exit 89
    fi
    command sleep "$@"
}
stop_worker() {
    printf 'stop\n'
    # A successful fallback collection cannot erase a failed initial wait.
    if [[ $outcome == late && $stop_status == 0 ]]; then WAITED_WORKER_STATUS=0; fi
    return "$stop_status"
}
wait_for_worker_exit() {
    [[ $1 == 100 ]] || exit 85
    if [[ $outcome == late ]]; then printf 'timeout\n'; return 1; fi
    if [[ $outcome != missing ]]; then WAITED_WORKER_STATUS=0; fi
}
append_session_diagnostic() {
    [[ $1 == "$PROGRESS_MONITOR_ERROR_FILE" && $2 == 'Progress monitor diagnostic:' ]] || exit 86
}
show_error_with_log() { [[ $1 == 'Download failed' ]] || exit 87; printf '%s\n' "$2"; }
run_progress_dialog
printf 'result %s\n' "$WORKER_STATUS"
'''
        monitor = r'''
trap 'printf "term\n" >receipt; exit 0' TERM
[[ $# == 6 && $2 == 900001 && $6 == 12345 ]] || exit 89
exec 4<>gate
printf '100\n'
exec 1>&-
if ! IFS= read -r -t 7 code <&4; then printf 'fallback\n' >receipt; exit 47; fi
printf '%s\n' "$code" >receipt
if [[ $code == missing || $code == late ]]; then exit 0; fi
exit "$code"
'''
        advice = 'Check the destination folder before retrying. The file may already be there.\n'
        unconfirmed = 'stop\nCould not confirm progress monitor exit after the dialog closed. '
        notice = 'Download process shutdown could not be confirmed. A download may still be active. '
        for outcome, receipt, stop_status, status, stdout, stderr in (
            ('0', '0', 0, 0, 'result 0\n', b''),
            ('missing', 'missing', 0, 1, 'The download worker exit status is unavailable. ' + advice, b''),
            ('late', 'late', 0, 1,
             'timeout\nstop\nWorker shutdown could not be confirmed within the time limit. ' + advice, b''),
            ('late', 'late', 1, 1,
             'timeout\nstop\nTimed out waiting for the download process. ' + notice + advice,
             b'Warning: worker shutdown could not be confirmed after the progress dialog closed.\n'),
            ('42', '42', 0, 1, 'stop\nThe progress monitor failed with status 42. ' + advice, b''),
            ('stalled', 'term', 1, 1, unconfirmed + notice + advice,
             b'Warning: worker shutdown could not be confirmed after a monitor failure.\n'),
            ('pause-failed', 'term', 0, 1, 'pause\n' + unconfirmed + advice, b''),
        ):
            with self.subTest(outcome=outcome, stop_status=stop_status), tempfile.TemporaryDirectory() as work:
                root = Path(work).resolve()
                os.mkfifo(root / 'progress')
                os.mkfifo(root / 'gate')
                media = root / 'saved.mkv'
                published = outcome in ('42', 'late')
                record = root / 'result'
                if published:
                    media.write_bytes(b'complete')
                    record.write_bytes(os.fsencode(media) + b'\n')
                (root / 'monitor').write_text(monitor, encoding='utf-8')
                completed = subprocess.run(
                    ['bash', '-s', '--', str(PROJECT / 'private-process-signals.sh'), outcome, str(stop_status)],
                    cwd=root, input=actor.encode(), capture_output=True, timeout=14, check=False,
                )
                self.assertEqual((root / 'dialog').read_bytes(), b'dialog\n')
                self.assertEqual((root / 'receipt').read_bytes(), (receipt + '\n').encode())
                self.assertEqual((root / 'released').exists(), outcome not in ('stalled', 'pause-failed'))
                if published:
                    self.assertEqual(media.read_bytes(), b'complete')
                    self.assertEqual(record.read_bytes(), os.fsencode(media) + b'\n')
                else:
                    self.assertFalse(media.exists())
                    self.assertFalse(record.exists())
                self.assertEqual((completed.returncode, completed.stdout, completed.stderr), (status, stdout.encode(), stderr))
                self.assertEqual((root / 'monitor.err').read_bytes(), b'')
                diagnostic = b'dialog diagnostic\n' if outcome == '0' else b''
                self.assertEqual((root / 'dialog.err').read_bytes(), diagnostic)

    def test_late_cancel_preserves_collected_worker_errors(self):
        """Only Cancel can reconcile a saved file, and it cannot override a worker error."""
        actor = gui_dialog_functions() + r'''
OUTPUT_DIR=$PWD RESULT_FILE=$PWD/result
dialog_status=$3
ZENITY_COMMAND=(bash -c 'exit "$1"' dialog "$dialog_status")
PROGRESS_PIPE=$PWD/channel PROGRESS_MONITOR=/dev/null PROGRESS_PROFILE=video
PROGRESS_DIALOG_ERROR_FILE=/dev/null PROGRESS_MONITOR_ERROR_FILE=/dev/null
requested=$1 monitor_state=$2
if [[ $requested != missing && $requested != refused ]]; then
    (exit "$requested") &
    WORKER_PID=$!
fi
stop_gui_children() {
    wait "$PROGRESS_MONITOR_PID" || exit 81
    PROGRESS_MONITOR_PID=''
    printf 'monitor\n'
    # Reap the stand-in even when shutdown could not be confirmed.
    [[ $monitor_state == stopped ]]
}
wait_for_worker_exit() { [[ $1 == 2 ]] || exit 82; return 1; }
stop_worker() {
    if [[ $requested == refused ]]; then
        printf 'refused\n'
        return 1
    fi
    if [[ -n $WORKER_PID ]]; then
        local code=0
        wait "$WORKER_PID" || code=$?
        WORKER_PID=''
        WAITED_WORKER_STATUS=$code
    fi
    printf 'collected %s\n' "${WAITED_WORKER_STATUS:-missing}"
}
show_success_dialog() { [[ $1 == "$PWD/video.mkv" ]] || exit 83; printf 'success\n'; }
show_error_with_log() {
    [[ $1 == 'Download failed' ]] || exit 84
    if [[ $dialog_status != 1 ]]; then
        printf '%s\n' "$2"
    elif [[ $WORKER_STATUS == 0 ]]; then
        [[ $2 == *'final media file could not be confirmed'* ]] || exit 86
        printf 'unconfirmed\n'
    else
        [[ $2 == "The download failed with status ${WORKER_STATUS}." ]] || exit 87
        printf 'error %s\n' "$WORKER_STATUS"
    fi
}
run_zenity_capture() { [[ $2 == --info ]] || exit 85; printf '%s\n' "$4"; }
run_progress_dialog
# The file may move after a late Cancel was reconciled with a published path.
if [[ ${4} == moved ]]; then mv -T -- video.mkv moved.mkv || exit 88; fi
handle_worker_result
'''
        cancel = '--text=The download was canceled.'
        uncertain = (
            '--text=Cancellation was requested, but process shutdown could not be confirmed.'
            ' Active private temporary files will be preserved until shutdown is confirmed.'
        )
        advice = ' Check the destination folder before retrying. The file may already be there.'
        timeout = 'The progress dialog timed out.' + advice
        failed = 'The progress dialog exited with status 42.' + advice
        active = ('The progress dialog exited with status 42. '
                  'Download process shutdown could not be confirmed. A download may still be active.' + advice)
        uncertain_timeout = (
            'The progress dialog timed out and process shutdown could not be confirmed.'
            ' Active private temporary files will be preserved until shutdown is confirmed.' + advice
        )
        for dialog, status, publication, monitor_state, expected, message in (
            (1, '0', 'saved', 'stopped', 0, 'success'),
            (1, '143', 'saved', 'stopped', 0, 'success'),
            (1, '0', 'moved', 'stopped', 1, 'unconfirmed'),
            (1, '143', 'moved', 'stopped', 1, 'unconfirmed'),
            (1, '13', 'saved', 'stopped', 13, 'error 13'),
            (1, '73', 'saved', 'stopped', 73, 'error 73'),
            (1, 'missing', 'saved', 'stopped', 130, cancel),
            (1, '143', 'no-receipt', 'stopped', 130, cancel),
            (1, '73', 'no-receipt', 'stopped', 130, cancel),
            (1, '0', 'no-receipt', 'stopped', 1, 'unconfirmed'),
            (1, '0', 'saved', 'unconfirmed', 130, uncertain),
            (1, '143', 'saved', 'unconfirmed', 130, uncertain),
            (5, '0', 'saved', 'stopped', 1, timeout),
            (5, '143', 'saved', 'stopped', 1, timeout),
            (5, '143', 'no-receipt', 'stopped', 1, timeout),
            (42, '0', 'saved', 'stopped', 1, failed),
            (42, '143', 'saved', 'stopped', 1, failed),
            (5, '0', 'saved', 'unconfirmed', 1, uncertain_timeout),
            (42, '0', 'saved', 'unconfirmed', 1, failed),
            (42, 'missing', 'saved', 'stopped', 1, failed),
            (42, 'refused', 'saved', 'stopped', 1, active),
            (42, 'refused', 'saved', 'unconfirmed', 1, active),
            (1, 'refused', 'saved', 'stopped', 130, uncertain),
            (5, 'refused', 'saved', 'stopped', 1, uncertain_timeout),
        ):
            with (self.subTest(dialog=dialog, status=status, publication=publication, monitor=monitor_state),
                  tempfile.TemporaryDirectory() as work):
                root = Path(work).resolve()
                os.mkfifo(root / 'channel', 0o600)
                media = root / 'video.mkv'
                media.write_bytes(b'media')
                record = root / 'result'
                published = publication != 'no-receipt'
                if published:
                    record.write_bytes(os.fsencode(media) + b'\n')
                result = subprocess.run(
                    ['bash', '-s', '--', status, monitor_state, str(dialog), publication],
                    input=actor.encode('utf-8'), cwd=root, capture_output=True, timeout=10, check=False,
                )
                collection = 'refused' if status == 'refused' else f'collected {status}'
                events = f'monitor\n{collection}\n{message}\n'.encode('ascii')
                warning = b'Warning: progress monitor shutdown could not be confirmed.\n'
                stderr = warning if monitor_state == 'unconfirmed' else b''
                if status == 'refused':
                    stderr += b'Warning: worker shutdown could not be confirmed after the progress dialog closed.\n'
                self.assertEqual((result.returncode, result.stdout, result.stderr), (expected, events, stderr))
                moved = root / 'moved.mkv'
                kept, absent = (moved, media) if publication == 'moved' else (media, moved)
                self.assertEqual(kept.read_bytes(), b'media')
                self.assertFalse(os.path.lexists(absent))
                self.assertEqual(os.path.lexists(record), published)
                if published:
                    self.assertEqual(record.read_bytes(), os.fsencode(media) + b'\n')

    def test_completion_actions_require_a_valid_dialog_status(self):
        actor = gui_dialog_functions() + r'''
RUNTIME_TMPDIR=$PWD
SCRIPT_PATH=$PWD/restart
LOG_FILE=$PWD/live
OUTPUT_DIR=$PWD
exec 3>&1
xdg-open() { [[ $# == 1 && $1 == "$OUTPUT_DIR" ]] || printf 'wrong target\n' >&3; printf 'open\n' >&3; }
reply=$1
code=$2
fault=$3
if [[ -n $fault ]]; then
    TEMP_DIR=$PWD/session STATE_DIR=$PWD/state LOG_TIMESTAMP=20260920-120000
    LOG_FILE=$TEMP_DIR/live
    rm() {
        if [[ $# == 3 && $1 == -f && $2 == -- && $3 == "$PWD/session/live" ]]; then
            printf 'refuse\n'
            return 1
        fi
        command rm "$@"
    }
else
    validated_retained_log_path() { printf -v "$1" '%s' retained; }
    show_error_with_log() {
        [[ $1 == 'Interface error' && $2 == 'The file was saved, but the completion dialog timed out.' ]] || exit 82
        printf 'timeout\n'
    }
fi
exec_zenity() {
    [[ $1 == --question ]] || return 81
    if [[ -e answered ]]; then
        [[ $2 == '--title=Cleanup warning' && $5 == '--ok-label=View log' &&
            $3 == '--text=The download completed, but its private live diagnostic log could not be deleted.'$'\n\n'* ]] || exit 85
        printf 'warning\n' >&3
        return 1
    fi
    for argument in "$@"; do
        case $argument in
            --extra-button=*|--ok-label=*|--cancel-label=*) printf '%s\n' "$argument" >&3 ;;
        esac
    done
    : >answered
    printf 'reply %s %s\n' "$code" "$reply" >&3
    printf '%s\n' "$reply"
    if [[ $code == 42 ]]; then
        printf 'synthetic diagnostic\n' >&2
    fi
    return "$code"
}
show_zenity_error() {
    [[ $ZENITY_STATUS == 70 && $1 == 'The file was saved, but Zenity could not display the completion dialog.' ]] || exit 83
    [[ $ZENITY_ERROR == 'synthetic diagnostic' ]] || exit 84
    printf 'error\n'
}
export DIALOG_PID=$BASHPID
show_success_dialog "$PWD/saved/media"
wait
'''
        cases = [(0, '', 'open\n'), (1, '', ''), (0, 'Unknown', ''), (1, 'Unknown', '')]
        for reply, accepted in (('View log', ''), ('New download', 'restart\n')):
            cases.extend(((0, reply, accepted), (1, reply, accepted), (5, reply, 'timeout\n'), (42, reply, 'error\n'),
                          (0, reply.lower(), ''), (1, reply.lower(), '')))
        scenarios = [(*case, '') for case in cases]
        scenarios.extend((
            (0, '', 'refuse\nwarning\nopen\n', 'cleanup'),
            (1, '', 'refuse\nwarning\n', 'cleanup'),
            (1, 'New download', 'refuse\nwarning\nrestart\n', 'cleanup'),
        ))
        buttons = b'--extra-button=New download\n--ok-label=Open folder\n--cancel-label=Close\n'
        for code, reply, expected, fault in scenarios:
            with self.subTest(reply=reply, code=code, fault=fault), tempfile.TemporaryDirectory() as work:
                root = Path(work).resolve()
                session = root
                state = root / 'state'
                if fault:
                    session = root / 'session'
                    session.mkdir(mode=0o700)
                    state.mkdir(mode=0o700)
                    media = root / 'saved' / 'media'
                    media.parent.mkdir()
                    media.write_bytes(b'complete')
                data = b'synthetic log https://example.invalid/video\n'
                (session / 'live').write_bytes(data)
                (root / 'restart').write_text(
                    '[[ $BASHPID == "$DIALOG_PID" && ! -e session && ! -L session ]] || exit 86\n'
                    "printf 'restart\\n'\n", encoding='ascii')
                options = ['-O', 'nocasematch'] if reply in ('view log', 'new download') else []
                result = subprocess.run(['bash', *options, '-s', '--', reply, str(code), fault], cwd=root,
                                        input=actor.encode('utf-8'),
                                        capture_output=True, timeout=10, check=False)
                self.assertEqual((result.returncode, result.stderr), (0, b''))
                self.assertEqual(result.stdout, buttons + f'reply {code} {reply}\n{expected}'.encode('ascii'))
                entries = {'answered', 'restart'}
                if fault:
                    self.assertEqual(list(media.parent.iterdir()), [media])
                    self.assertEqual(media.read_bytes(), b'complete')
                    entries.update(('saved', 'state'))
                    log, = state.iterdir()
                    self.assertRegex(log.name, r'^download-20260920-120000-[a-zA-Z0-9]{8}\.log\Z')
                    info = log.lstat()
                    self.assertTrue(stat.S_ISREG(info.st_mode))
                    self.assertEqual((stat.S_IMODE(info.st_mode), info.st_uid), (0o600, os.geteuid()))
                    rule = b'=' * 60
                    self.assertEqual(log.read_bytes(), b'\n'.join((
                        b'synthetic log [REDACTED_URL]', b'', rule, b'Diagnostic log information', rule,
                        b'Log file name: ' + os.fsencode(log.name), b'Log full path: ' + os.fsencode(log), rule, b'',
                    )))
                    if reply != 'New download':
                        entries.add('session')
                        self.assertEqual(list(session.iterdir()), [session / 'live'])
                        self.assertEqual((session / 'live').read_bytes(), data)
                elif code in (5, 42):
                    entries.add('live')
                    self.assertEqual((root / 'live').read_bytes(), data)
                self.assertEqual(set(os.listdir(root)), entries)

    def test_refused_restart_keeps_saved_media_and_cleanup_status(self):
        actor = gui_dialog_functions() + r'''
RUNTIME_TMPDIR=$PWD OUTPUT_DIR=$PWD RESULT_FILE=$PWD/result
TEMP_DIR=$PWD/session SCRIPT_PATH=$PWD/restart WORKER_STATUS=0
fault=$1
exec 3>&1
trap cleanup EXIT
exec_zenity() {
    case $1 in
        --question) printf 'New download\n'; return 1 ;;
        --error) printf '%s\n' "$3" >&3 ;;
        *) exit 81 ;;
    esac
}
rm() {
    [[ $# == 3 && $1 == -rf && $2 == -- ]] || exit 82
    if [[ $3 == "$PWD/session" ]]; then
        if [[ $fault == session && $CLEANUP_DONE == false ]]; then return 37; fi
    elif [[ $3 == "$PWD"/zenity-capture.???????? ]]; then
        if [[ $fault == capture ]]; then return 1; fi
    else
        exit 83
    fi
    command rm "$@"
}
if [[ $fault == bash ]]; then
    PATH=$PWD/bin
fi
# Keep errexit active across the same simple calls as in main.
handle_worker_result
exit 84
'''
        message = b'The file was saved, but a new download could not be started.'
        warning = b'Warning: unable to remove the private Zenity capture.\n'
        for fault, status, stdout, stderr in (
            ('missing', 127, b'--text=' + message + b'\n', b''),
            ('directory', 126, b'--text=' + message + b'\n', b''),
            ('bash', 127, b'--text=' + message + b'\n', b''),
            ('session', 37, b'--text=' + message + b'\n', b''),
            ('capture', 1, b'', warning * 3 + b'Error: ' + message + b'\n' + warning),
        ):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as work:
                root = Path(work).resolve()
                media = root / 'media'
                media.write_bytes(b'complete')
                record = os.fsencode(media) + b'\n'
                (root / 'result').write_bytes(record)
                (root / 'session').mkdir()
                restart = root / 'restart'
                if fault == 'directory':
                    restart.mkdir()
                elif fault != 'missing':
                    restart.write_text('exit 85\n', encoding='ascii')
                if fault == 'bash':
                    (root / 'bin').mkdir()
                    for tool in ('mktemp', 'realpath', 'rm', 'stat', 'tail'):
                        (root / 'bin' / tool).symlink_to(Path('/usr/bin') / tool)
                result = subprocess.run(['bash', '-s', '--', fault], cwd=root, input=actor.encode(),
                                        capture_output=True, timeout=10)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (status, stdout, stderr))
                self.assertEqual(media.read_bytes(), b'complete')
                self.assertEqual((root / 'result').read_bytes(), record)
                self.assertFalse((root / 'session').exists())
                self.assertEqual(len(list(root.glob('zenity-capture.*'))), int(fault == 'capture'))

    def test_zenity_capture_retains_ownership_after_failed_removal(self):
        actor = gui_dialog_functions() + r'''
RUNTIME_TMPDIR=$PWD
mode=$1
exec 3>&1
trap cleanup EXIT
trap 'handle_gui_signal 143' TERM
exec_zenity() {
    printf 'dialog %s\n' "$1" >&3
    printf 'PRIVATE_FIXTURE\n'
    return 1
}
rm() {
    [[ $# == 3 && $1 == -rf && $2 == -- && $3 == "$PWD"/zenity-capture.???????? ]] || exit 81
    [[ -d $3 && ! -L $3 && $(<"$3/stdout") == PRIVATE_FIXTURE ]] || exit 82
    printf 'remove %s\n' "$CLEANUP_DONE"
    if [[ ! -e refused ]]; then
        : >refused
        printf 'PRIVATE_FIXTURE\n' >&2
        return 1
    fi
    [[ $mode != persistent ]] || return 1
    command rm "$@" || exit 86
    if [[ $mode == signal ]]; then
        kill -TERM "$BASHPID" || exit 87
        printf 'signal %s\n' "$DEFERRED_SIGNAL_STATUS"
    fi
}
run_zenity_capture answer --entry
[[ $answer == PRIVATE_FIXTURE && $ZENITY_STATUS == 1 && -z $ZENITY_PID ]] || exit 83
if [[ $mode == replace ]]; then
    mv -- "$ZENITY_CAPTURE_DIR" original
    mkdir -- "$ZENITY_CAPTURE_DIR"
    printf 'foreign\n' >"$ZENITY_CAPTURE_DIR/stdout"
elif [[ $mode != exit ]]; then
    next=old
    run_zenity_capture next --info
    [[ $mode != signal ]] || exit 88
    if [[ $mode == persistent ]]; then
        [[ $ZENITY_STATUS == 70 && -z $next ]] || exit 84
    else
        [[ $ZENITY_STATUS == 1 && $next == PRIVATE_FIXTURE ]] || exit 85
    fi
fi
exit 143
'''
        refusal = b'Warning: unable to remove the private Zenity capture.\n'
        unknown = b'Warning: unable to confirm the private Zenity capture identity.\n'
        first = b'dialog --entry\nremove false\n'
        for mode, actions, warnings, remaining in (
            ('exit', b'remove true\n', refusal, []),
            ('next', b'remove false\ndialog --info\nremove false\n', refusal, []),
            ('signal', b'remove false\nsignal 143\n', refusal, []),
            ('persistent', b'remove false\nremove true\n', refusal * 3, [b'PRIVATE_FIXTURE\n']),
            ('replace', b'', refusal + unknown, [b'foreign\n']),
        ):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                result = subprocess.run(['bash', '-s', '--', mode], cwd=root, input=actor.encode('utf-8'),
                                        capture_output=True, timeout=10, check=False)
                self.assertEqual((result.returncode, result.stdout), (143, first + actions))
                self.assertTrue((root / 'refused').is_file())
                self.assertEqual(result.stderr, warnings)
                self.assertEqual([(p / 'stdout').read_bytes() for p in root.glob('zenity-capture.*')], remaining)
                if mode == 'replace':
                    self.assertEqual((root / 'original/stdout').read_bytes(), b'PRIVATE_FIXTURE\n')

    def test_gui_session_registers_only_owned_paths(self):
        source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
STATE_DIR=$PWD/state
RUNTIME_TMPDIR="$PWD/runtime été"
PROFILE=audio OUTPUT_DIR=$PWD DOWNLOAD_SCRIPT=unused URL=https://example.invalid/fixture
stage=$1 fault=$2
exec 3>&1
trap cleanup EXIT
trap 'handle_gui_signal 143; printf "deferred %s\n" "$DEFERRED_SIGNAL_STATUS" >&3' TERM
show_error() { printf '%s\n' "$1"; }
signal_gui_children() {
    [[ $1 == TERM && ! $ZENITY_PID && ! $PROGRESS_MONITOR_PID ]] || exit 81
    [[ $SIGNAL_REGISTRATION_ACTIVE == false ]] || exit 82
    if [[ -n $TEMP_DIR ]]; then printf 'directory\n'; fi
    if [[ -n $LOG_FILE ]]; then printf 'log\n'; fi
}
mktemp() {
    local parent target kind path template=${*: -1} status=0
    case $template in
        yt-dlp-gui.XXXXXXXX)
            kind=directory parent=$RUNTIME_TMPDIR
            [[ $# == 3 && $1 == -d && $2 == "--tmpdir=$parent" ]] || return 83 ;;
        live-download-log.XXXXXXXX)
            kind=log parent=$TEMP_DIR
            [[ -n $parent && $# == 2 && $1 == "--tmpdir=$parent" ]] || return 84 ;;
        *) command mktemp "$@"; return ;;
    esac
    if [[ $stage != "$kind" ]]; then command mktemp "$@"; return; fi
    target=$PWD/foreign
    path="$parent/${template%XXXXXXXX}abcdefgh"
    case $fault in
        failure) printf '%s\n' "$target" || return 88; status=73 ;;
        signal-failure) status=73 ;;
        failed-valid) command mktemp "$@" || return 88; status=73 ;;
        empty) : ;;
        outside) printf '%s\n' "$target" ;;
        link)
            ln -s -- "$target" "$path" || return 86
            printf '%s\n' "$path" ;;
        hard-link)
            path=$(command mktemp "$@") || return 88
            ln -- "$path" "$PWD/pinned" || return 89
            printf '%s\n' "$path" ;;
        nonempty)
            path=$(command mktemp "$@") || return 88
            printf 'untrusted\n' >"$path" || return 89
            printf '%s\n' "$path" ;;
        extra-lf) command mktemp "$@" && printf '\n' ;;
        mode)
            path=$(command mktemp "$@") || return 88
            chmod g+r -- "$path" || return 89
            printf '%s\n' "$path" ;;
        signal|valid) command mktemp "$@" ;;
        *) return 87 ;;
    esac || return 88
    printf 'inject %s %s\n' "$kind" "$fault" >&3 || return 85
    if [[ ${fault} == signal || ${fault} == signal-failure ]]; then kill -TERM "$$" || return 90; fi
    return "$status"
}
prepare_gui_session
[[ -p $PROGRESS_PIPE && -f $LOG_FILE && $(<"$URL_FILE") == https://example.invalid/fixture ]] || exit 88
printf 'prepared\n'
'''
        for stage, message in (('directory', b'Unable to create the temporary working directory.\n'),
                               ('log', b'Unable to create the private live diagnostic log.\n')):
            faults = ('failure', 'failed-valid', 'empty', 'outside', 'link', 'extra-lf', 'mode', 'signal',
                      'signal-failure', 'valid')
            if stage == 'log':
                faults += ('hard-link', 'nonempty')
            for fault in faults:
                with self.subTest(stage=stage, fault=fault), tempfile.TemporaryDirectory() as work:
                    root = Path(work)
                    runtime = root / 'runtime été'
                    runtime.mkdir(mode=0o700)
                    foreign = root / 'foreign'
                    if stage == 'directory':
                        foreign.mkdir(mode=0o700)
                        foreign = foreign / 'keep'
                    foreign.write_bytes(b'PRIVATE_FIXTURE\n')
                    with foreign.open('rb') as original:
                        result = subprocess.run(
                            ['bash', '-s', '--', stage, fault], input=actor.encode('utf-8'),
                            cwd=root, capture_output=True, timeout=10, check=False,
                        )
                        self.assertTrue(foreign.is_file())
                        self.assertTrue(os.path.samestat(os.fstat(original.fileno()), foreign.lstat()))
                        self.assertEqual(foreign.read_bytes(), b'PRIVATE_FIXTURE\n')
                    events = f'inject {stage} {fault}\n'.encode('ascii')
                    if fault == 'valid':
                        status = 0
                        events += b'prepared\ndirectory\nlog\n'
                    elif fault == 'signal-failure':
                        # Replay TERM before showing an error or registering any further path.
                        status = 143
                        events += b'deferred 143\n' + (b'directory\n' if stage == 'log' else b'')
                    elif fault == 'signal':
                        status = 143
                        events += b'deferred 143\ndirectory\n' + (b'log\n' if stage == 'log' else b'')
                    else:
                        status = 1
                        events += message + (b'directory\n' if stage == 'log' else b'')
                    self.assertEqual((result.returncode, result.stdout, result.stderr), (status, events, b''))
                    self.assertEqual(list((root / 'state').iterdir()), [])
                    if fault == 'hard-link':
                        self.assertEqual((root / 'pinned').read_bytes(), b'')
                    if stage == 'directory' and fault in ('link', 'failed-valid', 'extra-lf', 'mode'):
                        # A rejected receipt grants no authority to remove even an empty directory.
                        (remaining,) = runtime.iterdir()
                        self.assertEqual(remaining.is_symlink(), fault == 'link')
                        self.assertEqual(list(remaining.iterdir()), [remaining / 'keep'] if fault == 'link' else [])
                    else:
                        self.assertEqual(list(runtime.iterdir()), [])

    def test_zenity_diagnostic_rechecks_ownership_after_question(self):
        source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
RUNTIME_TMPDIR="$PWD/runtime été"
trap cleanup EXIT
fault=$1
trap 'handle_gui_signal 143' TERM
stat() {
    if [[ ${*: -1} == "$RUNTIME_TMPDIR"/zenity-diagnostic.????????/diagnostic.txt &&
        ! -e injected && $fault == @(during-write|signal|denied) ]]; then
        command stat "$@" || exit 88
        case $fault in
            during-write)
                mv -- "${*: -1}" saved || exit 89
                printf 'replacement\n' >"${*: -1}" || exit 90 ;;
            signal) kill -TERM "$$" || exit 91 ;;
            denied) printf 'denied\n' >injected; return 1 ;;
        esac
        printf '%s\n' "$fault" >injected
    else
        command stat "$@"
    fi
}
if [[ $fault == retry ]]; then
    rmdir() {
        [[ $# == 2 && $1 == -- && $2 == "$ZENITY_DIAGNOSTIC_DIR" ]] || exit 86
        [[ ! -e $2/diagnostic.txt ]] || exit 87
        printf 'rmdir\n'
        if [[ $CLEANUP_DONE == false ]]; then return 1; fi
        command rmdir "$@"
    }
fi
run_zenity_capture() {
    local dir=$ZENITY_DIAGNOSTIC_DIR
    ZENITY_STATUS=0
    case $2 in
        --question)
            [[ $(<"$dir/diagnostic.txt") == 'fixture [REDACTED_URL]' ]] || exit 80
            printf 'question\n'
            case $fault in
                directory)
                    mv -- "$dir" saved
                    mkdir -m 700 -- "$dir"
                    mv -- saved/diagnostic.txt "$dir/diagnostic.txt" ;;
                file|close)
                    mv -- "$dir/diagnostic.txt" saved
                    printf 'replacement\n' >"$dir/diagnostic.txt"
                    if [[ $fault == close ]]; then ZENITY_STATUS=1; fi ;;
                extra) printf 'other\n' >"$dir/other" ;;
                sibling)
                    printf 'other\n' >"$dir/other"
                    if resolve_viewable_diagnostic reply temporary "$dir" "$dir/other"; then
                        exit 81
                    fi
                    command rm -- "$dir/other" ;;
                hard-link) ln -- "$dir/diagnostic.txt" saved ;;
                normal|after-view|retry) ;;
                *) exit 82 ;;
            esac ;;
        --text-info)
            [[ $4 == "--filename=$dir/diagnostic.txt" ]] || exit 83
            printf 'viewer\n'
            if [[ $fault == after-view ]]; then
                mv -- "$dir/diagnostic.txt" saved
                printf 'replacement\n' >"$dir/diagnostic.txt"
            fi ;;
        --error)
            if [[ $fault == during-write || $fault == denied ]]; then
                [[ $4 == $'--text=Synthetic diagnostic\n\nA safe diagnostic could not be prepared.' ]] || exit 92
            else
                [[ $4 == '--text=The diagnostic is no longer available.' ]] || exit 84
            fi
            printf 'refused\n' ;;
        *) exit 85 ;;
    esac
}
ZENITY_ERROR='fixture https://example.invalid/private'
show_zenity_error 'Synthetic diagnostic'
exit 42
'''
        for fault in ('normal', 'sibling', 'directory', 'file', 'close', 'extra',
                      'hard-link', 'after-view', 'retry', 'during-write', 'signal', 'denied'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                runtime = root / 'runtime été'
                runtime.mkdir(mode=0o700)
                result = subprocess.run(
                    ['bash', '-s', '--', fault], input=actor.encode('utf-8'), cwd=root,
                    capture_output=True, timeout=10, check=False,
                )
                if fault in ('during-write', 'signal', 'denied'):
                    self.assertEqual((root / 'injected').read_bytes(), fault.encode('ascii') + b'\n')
                    self.assertEqual(result.returncode, 143 if fault == 'signal' else 42, result.stderr)
                    if fault == 'signal':
                        self.assertEqual(result.stdout, b'')
                        self.assertEqual(list(runtime.iterdir()), [])
                    else:
                        self.assertEqual(result.stdout, b'refused\n')
                        (remaining,) = runtime.iterdir()
                        self.assertEqual((remaining / 'diagnostic.txt').read_bytes(),
                                         b'replacement\n' if fault == 'during-write' else b'')
                    continue
                self.assertEqual(result.returncode, 42, result.stderr)
                expected = b'question\n'
                if fault in ('directory', 'file', 'hard-link'):
                    expected += b'refused\n'
                elif fault != 'close':
                    expected += b'viewer\n'
                if fault == 'retry':
                    expected += b'rmdir\nrmdir\n'
                self.assertEqual(result.stdout, expected)
                if fault == 'retry':
                    self.assertIn(b'unable to remove the private Zenity diagnostic directory', result.stderr)
                    self.assertEqual(list(runtime.iterdir()), [])
                    continue
                if fault in ('normal', 'sibling'):
                    self.assertEqual(result.stderr, b'')
                    self.assertEqual(list(runtime.iterdir()), [])
                    continue
                self.assertEqual(len(list(runtime.iterdir())), 1, 'cleanup removed an unowned entry')
                (remaining,) = runtime.iterdir()
                if fault == 'extra':
                    self.assertEqual(list(remaining.iterdir()), [remaining / 'other'])
                    self.assertEqual((remaining / 'other').read_bytes(), b'other\n')
                elif fault in ('directory', 'hard-link'):
                    self.assertEqual((remaining / 'diagnostic.txt').read_bytes(), b'fixture [REDACTED_URL]\n')
                    if fault == 'hard-link':
                        self.assertTrue((root / 'saved').samefile(remaining / 'diagnostic.txt'))
                else:
                    self.assertEqual((remaining / 'diagnostic.txt').read_bytes(), b'replacement\n')
                self.assertIn(b'Warning:', result.stderr)
                self.assertNotIn(b'example.invalid', result.stderr)

    def test_zenity_capture_rejects_an_unconfirmed_directory(self):
        source = (PROJECT / 'download-video-gui.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
RUNTIME_TMPDIR=$PWD
trap cleanup EXIT
mktemp() { printf '%s/zenity-capture.abcdefgh\n' "$PWD"; }
exec_zenity() { exit 83; }
rm() { exit 84; }
if [[ $1 == denied ]]; then
    stat() { printf 'refused\n' >>stat-calls; return 1; }
fi
for attempt in 1 2; do
    answer=old
    run_zenity_capture answer --entry
    [[ -z $answer && $ZENITY_STATUS == 70 && -n $ZENITY_CAPTURE_DIR ]] || exit 85
done
exit 19
'''
        for mode in ('denied', 'link'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                capture = root / 'zenity-capture.abcdefgh'
                if mode == 'link':
                    capture.symlink_to(root)
                else:
                    capture.mkdir(mode=0o700)
                result = subprocess.run(['bash', '-s', '--', mode], cwd=root, input=actor.encode('utf-8'),
                                        capture_output=True, timeout=10, check=False)
                self.assertEqual((result.returncode, result.stdout), (19, b''))
                self.assertTrue(capture.is_dir())
                self.assertEqual(capture.is_symlink(), mode == 'link')
                self.assertFalse((capture / 'stdout').exists() or (capture / 'stderr').exists())
                if mode == 'denied':
                    self.assertTrue((root / 'stat-calls').read_bytes().startswith(b'refused\n'))

    def test_runtime_output_failure_stops_the_record_and_preserves_probe_errors(self):
        source = (PROJECT / 'runtime-manager.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = source.removesuffix('main "$@"\n') + r'''
YTDLP_ROOT=/mock/yt
YTDLP_ASSET=yt-dlp_linux
YTDLP_CHANNEL=${4:-stable}
DENO_ROOT=/mock/deno
RUNTIME_VALIDATE_TIMEOUT_SECONDS=5
observed_version=${5:-2026.11.23}
require_runtime() {
    is_valid_ytdlp_version "${observed_version}" || exit 81
    VALIDATED_YTDLP_VERSION=${observed_version}
    VALIDATED_YTDLP_PATH=/mock/yt/${observed_version}/yt-dlp_linux
    VALIDATED_DENO_VERSION=2.9.5
    VALIDATED_DENO_PATH=/mock/deno/2.9.5/deno
}
capture_bounded_timed_output() {
    [[ $# == 8 && $1 == probe_output && $3 == 5 && $4 == /mock/yt-dlp &&
        $5 == --ignore-config && $6 == --no-plugin-dirs && $7 == --no-update && $8 == --version ]] || exit 81
    [[ $LC_ALL == C && $YTDLP_NO_PLUGINS == 1 ]] || exit 84
    probe_output=2026.11.23
    return "$producer"
}
index=0
printf() {
    ((index += 1))
    if ((index == fault)); then
        builtin printf '%s\n' "injected $index" >&2
        return 74
    fi
    builtin printf "$@"
}
fault=$2 producer=$3
case $1 in
    prepare) dispatch_runtime_command prepare require ;;
    versions) dispatch_runtime_command versions ;;
    probe)
        reply=''
        LC_ALL=C.UTF-8 YTDLP_NO_PLUGINS=0
        run_ytdlp_probe reply /mock/yt-dlp --version
        probe_rc=$?
        [[ $LC_ALL == C.UTF-8 && $YTDLP_NO_PLUGINS == 0 ]] || exit 85
        if ((fault == 0)); then
            [[ $reply == 2026.11.23 ]] || exit 82
        else
            [[ -z $reply ]] || exit 83
        fi
        builtin printf '%s' "$reply"
        exit "$probe_rc"
        ;;
esac
'''
        for action, producer, records in (
                ('prepare', 0, (b'runtime-contract=1\n', b'yt-dlp-path=/mock/yt/2026.11.23/yt-dlp_linux\n',
                                b'yt-dlp-version=2026.11.23\n', b'deno-path=/mock/deno/2.9.5/deno\n',
                                b'deno-version=2.9.5\n')),
                ('versions', 0, (b'yt-dlp 2026.11.23 (stable)\n', b'Deno 2.9.5\n')),
                ('probe', 0, (b'2026.11.23',)), ('probe', 17, (b'2026.11.23',))):
            for fault in range(len(records) + 1):
                with self.subTest(action=action, producer=producer, fault=fault):
                    result = subprocess.run(['bash', '-c', actor, 'actor', action, str(fault), str(producer)],
                                            stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
                    self.assertEqual(result.stderr, f'injected {fault}\n'.encode('ascii') if fault else b'')
                    self.assertEqual(result.returncode, producer or (74 if fault else 0))
                    self.assertEqual(result.stdout, b''.join(records[:fault - 1] if fault else records))
        for policy in ('stable', 'nightly'):
            for version, channel in (('2026.11.23', 'stable'), ('2026.11.23.215500', 'nightly')):
                with self.subTest(policy=policy, installed=version):
                    result = subprocess.run(['bash', '-c', actor, 'actor', 'versions', '0', '0', policy, version],
                                            stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
                    self.assertEqual((result.returncode, result.stderr), (0, b''))
                    self.assertEqual(result.stdout, f'yt-dlp {version} ({channel})\nDeno 2.9.5\n'.encode('ascii'))

    def test_monitor_distinguishes_reader_departure_from_output_failure(self):
        with tempfile.TemporaryDirectory() as work, ExitStack() as stack:
            log = Path(work) / 'log'
            log.write_bytes(b'YTDLP_POSTPROCESS|started|MediaPublication\n')
            full = stack.enter_context(open('/dev/full', 'wb', buffering=0))
            reader, writer = os.pipe2(os.O_NONBLOCK)
            stack.callback(os.close, writer)
            reader_stream = stack.enter_context(os.fdopen(reader, 'rb'))
            capacity = fcntl.fcntl(writer, fcntl.F_GETPIPE_SZ)
            self.assertEqual(os.write(writer, b'x' * capacity), capacity)
            with self.assertRaises(BlockingIOError):
                os.write(writer, b'x')

            # A different start time drains the log without waiting for this parent.
            start = int(Path('/proc/self/stat').read_bytes().rsplit(b') ', 1)[1].split()[19])
            command = ['bash', str(PROJECT / 'progress-monitor.sh'), str(log), str(os.getpid()),
                       'result', 'video', work, str(start + 1)]
            for sink, output, status in (('capture', subprocess.PIPE, 0), ('full', full, 74),
                                         ('backpressure', writer, 74), ('gone', writer, 0)):
                if sink == 'gone':
                    reader_stream.close()
                for ignored in (False, True):
                    with self.subTest(sink=sink, ignored=ignored):
                        prefix = ['bash', '-c', 'trap "" PIPE; exec "$@"', 'parent'] if ignored else []
                        result = subprocess.run(prefix + command, cwd=work, stdin=subprocess.DEVNULL,
                                                stdout=output, stderr=subprocess.PIPE, timeout=5)
                        self.assertEqual(result.returncode, status, result.stderr)
                        self.assertEqual(result.stderr, b'Error: unable to write progress output.\n' if status else b'')
                        if sink == 'capture':
                            self.assertEqual(result.stdout, b'92\n# Copying the validated media to the destination...\n'
                                             b'92\n# Download ended before the final file was confirmed.\n')

    def test_monitor_collects_its_idle_delay(self):
        """A foreground pause must retire before the monitor reports termination."""
        actor = r'''
exec 9>&1
paused=false
sleep() {
    [[ $paused == false && $# == 1 && $1 == 0.4 ]] || exit 81
    paused=true
    python3 -I -B delay.py "$BASHPID" "$1" "$cause"
}
cause=$1
monitor=$2
shift 2
source "$monitor"
'''
        # A separate witness descriptor keeps communicate() open even if the
        # monitor disappears early. Never send a signal to an unverified PID.
        delay = r'''
import os, select, signal, sys
pid, seconds, cause = sys.argv[1:]
assert os.getppid() == int(pid)
private = not os.path.exists('/proc/self/fd/3') and all(
    os.path.samefile(f'/proc/self/fd/{fd}', '/dev/null') for fd in (0, 1, 2))
parent = os.pidfd_open(int(pid))
try:
    assert os.getppid() == int(pid)
    if cause != 'failure':
        signal.pidfd_send_signal(parent, getattr(signal, 'SIG' + cause))
    early = bool(select.select([parent], [], [], float(seconds) if cause != 'failure' else 0)[0])
    os.write(9, f'delay {cause} {private} {early}\n'.encode('ascii'))
finally:
    os.close(parent)
sys.exit(37 if cause == 'failure' else 0)
'''
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / 'delay.py').write_text(delay, encoding='utf-8')
            (root / 'log').touch()
            for cause, status in (('HUP', 129), ('INT', 130), ('TERM', 143), ('failure', 37)):
                with self.subTest(cause=cause):
                    result = subprocess.run(
                        ['env', '--default-signal=HUP', '--default-signal=INT', '--default-signal=TERM',
                         'bash', '-c', actor, 'fixture', cause,
                         str(PROJECT / 'progress-monitor.sh'),
                         'log', str(os.getpid()), 'result', 'video', work],
                        cwd=work, input=b'', capture_output=True, timeout=6)
                    self.assertEqual(result.stdout, b'1\n# Analyzing the webpage...\n'
                                     + f'delay {cause} True False\n'.encode('ascii'))
                    self.assertEqual(result.returncode, status)
                    self.assertEqual(result.stderr, b'Error: progress polling delay failed.\n'
                                     if cause == 'failure' else b'')

    def test_inventory_wait_requires_a_new_producer(self):
        """Constrain only the EXIT inventory, after validating its directory."""
        source = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        anchor = "    mapfile -d '' -t inventory < <("
        self.assertEqual(source.count(anchor), 1)
        inject = r'''
    [[ ${!:-} == "$prior" ]] || exit 80
    ulimit -Sn "$limit" || exit 81
    printf 'limit %s\n' "$limit"
'''
        actor = source.removesuffix('main "$@"\n').replace(anchor, inject + anchor) + r'''
OUTPUT_DIR=$PWD
PRIVATE_ARIA2_STAGING=$PWD/.yt-dlp-aria2.ABCDef12
get_path_identity PRIVATE_ARIA2_STAGING_IDENTITY "$PRIVATE_ARIA2_STAGING" directory
limit=$1
prior=''
if [[ $2 == previous ]]; then
    ( exit 27 ) &
    prior=$!
    rc=0
    builtin wait "$prior" || rc=$?
    [[ $rc == 27 ]] || exit 82
fi
mapfile() {
    printf 'reader\n'
    builtin mapfile "$@"
}
wait() {
    local rc=0
    [[ $# == 1 && $1 =~ ^[1-9][0-9]*$ && $1 != "$prior" ]] || exit 83
    builtin wait "$1" || rc=$?
    ((rc != 127)) || exit 84
    printf 'collected\n'
    return "$rc"
}
trap cleanup EXIT
exit 42
'''
        # With only stdin/out/err open, four slots cannot hold the pipe.
        # Five allow a producer but not Bash's additional redirection copy.
        for limit in (4, 5, 64):
            for prior in ('none', 'previous'):
                with self.subTest(limit=limit, prior=prior), tempfile.TemporaryDirectory() as work:
                    staging = Path(work) / '.yt-dlp-aria2.ABCDef12'
                    staging.mkdir(mode=0o700)
                    marker = staging / '.yt-dlp-aria2-owner-v1'
                    marker.write_bytes(b'yt-dlp-aria2-private-staging-v1\n')
                    marker.chmod(0o600)
                    media = staging / 'item-000.download'
                    media.write_bytes(b'preserve')
                    media.chmod(0o600)
                    before = media.stat()
                    result = subprocess.run(
                        ['bash', '-s', '--', str(limit), prior], input=actor.encode(), cwd=work,
                        capture_output=True, timeout=5, env={**os.environ, 'LC_ALL': 'C'},
                    )
                    events = {4: b'', 5: b'collected\n', 64: b'reader\ncollected\n'}
                    expected = f'limit {limit}\n'.encode('ascii') + events[limit]
                    self.assertEqual((result.returncode, result.stdout), (42, expected), result.stderr)
                    if limit == 64:
                        self.assertEqual(result.stderr, b'')
                        self.assertFalse(staging.exists())
                    else:
                        self.assertIn(b'Too many open files', result.stderr)
                        self.assertIn(b'preserving ambiguous active private aria2 staging directory', result.stderr)
                        self.assertTrue(os.path.samestat(before, media.stat()))
                        self.assertEqual(media.read_bytes(), b'preserve')
                        self.assertEqual(marker.read_bytes(), b'yt-dlp-aria2-private-staging-v1\n')

    def test_runtime_attestation_cleanup_rechecks_identity(self):
        """A failed removal must not authorize EXIT to remove a replacement."""
        source = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = r'''source ./engine
project=$1
fault=$2
YTDLP_ARIA2_SKIP_RUNTIME_UPDATE=0
YTDLP_ARIA2_MANAGED_RUNTIME_UPDATE=0
is_supported_download_platform() { return 0; }
require_engine_command() { :; }
realpath() { [[ $3 == ./engine ]] || exit 81; printf '%s/download-video.sh\n' "$project"; }
python3() { [[ $4 == --check-capabilities ]] || exit 82; }
resolve_lock_root() { printf -v "$1" '%s' "$PWD"; }
run_supervised_command() {
    [[ $2 == prepare && $3 == require && /proc/$BASHPID/fd/1 -ef $RUNTIME_ATTESTATION_TMP ]] || exit 83
    printf '%s\n' runtime-contract=1 "yt-dlp-path=$PWD/yt-dlp/2026.06.09/yt-dlp_linux" \
        yt-dlp-version=2026.06.09 "deno-path=$PWD/deno/2.3.0/deno" deno-version=2.3.0
    DOWNLOAD_STATUS=0
}
stat() {
    if [[ $fault == stat-once && $MANAGED_RUNTIME_ATTESTED == true && $# == 4 &&
        $1 == -c && $2 == '%d:%i' && $3 == -- && $4 == "$PWD"/.runtime-attestation.???????? &&
        ! -e attempted ]]; then
        printf '%s\n' "$4" >attempted
        return 17
    fi
    command stat "$@"
}
rm() {
    [[ $# == 3 && $1 == -f && $2 == -- && $3 == "$PWD"/.runtime-attestation.???????? ]] || exit 84
    if [[ ! -e attempted ]]; then
        printf '%s\n' "$3" >attempted
        if [[ $fault == replace ]]; then
            mv -- "$3" held || exit 85
            mv -- replacement "$3" || exit 86
        fi
        return 17
    fi
    command rm "$@"
}
trap cleanup EXIT
initialize_runtime_dependencies
exit 87
'''
        for fault in ('retry', 'replace', 'stat-once'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as work:
                root = Path(work).resolve()
                (root / 'engine').write_text(source.removesuffix('main "$@"\n'), encoding='utf-8')
                other = root / 'replacement'
                other.write_bytes(b'preserve')
                original = other.stat()
                result = subprocess.run(['bash', '-c', actor, 'fixture', str(PROJECT), fault], cwd=root,
                                        stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
                self.assertEqual(result.returncode, 1 if fault == 'stat-once' else 17, result.stderr)
                receipt = Path((root / 'attempted').read_text().removesuffix('\n'))
                self.assertEqual(receipt.parent, root)
                if fault == 'stat-once':
                    self.assertEqual(result.stdout, b'')
                    self.assertEqual(result.stderr, b'Error: unable to confirm initial removal of the private runtime attestation.\n')
                if fault != 'replace':
                    self.assertFalse(os.path.lexists(receipt))
                else:
                    self.assertTrue(receipt.is_file(), result.stderr)
                    self.assertTrue(os.path.samestat(original, receipt.lstat()))
                    self.assertEqual(receipt.read_bytes(), b'preserve')
                    self.assertIn(b'unable to confirm removal of the private runtime attestation', result.stderr)

    def test_capture_open_failure_precedes_worker_admission(self):
        for option in ('+o', '-o'):
            with self.subTest(posix=option == '-o'):
                self._check_capture_failures(option)

    def _check_capture_failures(self, mode):
        source = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(source.endswith('main "$@"\n'))
        actor = r'''
# The caller may already export POSIXLY_CORRECT. Select the mode before sourcing.
set "$4" posix
source ./engine
DOWNLOAD_STATUS=39
run_supervised_ytdlp() { exit 81; }
run_supervised_command() { exit 82; }
case $1 in
    runtime)
        project=$2
        YTDLP_ARIA2_SKIP_RUNTIME_UPDATE=0
        YTDLP_ARIA2_MANAGED_RUNTIME_UPDATE=0
        # Optional in the test environment. Only command lookup may run.
        ffmpeg() { exit 87; }
        ffprobe() { exit 88; }
        realpath() { [[ $3 == ./engine ]] || exit 83; printf '%s/download-video.sh\n' "$project"; }
        resolve_lock_root() { printf -v "$1" '%s' "$PWD"; }
        finish_signal_registration() {
            [[ -f $RUNTIME_ATTESTATION_TMP ]] || exit 84
            mv -- "$RUNTIME_ATTESTATION_TMP" held
            mkdir -- "$RUNTIME_ATTESTATION_TMP"
            printf 'admitted\n'
        }
        initialize_runtime_dependencies ;;
    plan)
        YTDLP_BIN=fixture YTDLP_BATCH_FILE_TMP=batch PRIVATE_ARIA2_PLAN=$PWD
        YT_DLP_OPTIONS=()
        plan_selected_transport ;;
    publish)
        PRIVATE_ARIA2_METADATA=$PWD/metadata PRIVATE_ARIA2_HELPER=fixture
        FINAL_OUTPUT_DIR=$PWD/destination FINAL_OUTPUT_IDENTITY=1:2
        MEDIA_WORKSPACE=$PWD PATH_RECORD_FD_PATH=record MACHINE_PROGRESS=true MODE=video
        printf '%s\n' "$PWD/clip.mkv" >record
        get_path_identity PRIVATE_ARIA2_METADATA_IDENTITY "$PRIVATE_ARIA2_METADATA" directory || exit 89
        fault=$3
        if [[ $fault != moved ]]; then
            trap 'if ! remove_active_private_aria2_sensitive_metadata; then printf "sweep vetoed\n" >&2; fi' EXIT
        fi
        validate_final_media_file() {
            [[ $# == 2 && $1 == "$PWD/clip.mkv" && $2 == video ]] || exit 85
            if [[ $fault == moved ]]; then
                mv -- metadata held || exit 93
            fi
        }
        if [[ $fault == replaced* || $fault == close ]]; then
            run_supervised_command() {
                [[ $4 == fixture && $5 == publish-media ]] || exit 90
                [[ metadata/published-path -ef /proc/$BASHPID/fd/1 ]] || exit 92
                printf '%s\n' "${PUBLICATION_RECORD_IDENTITY-}" >created
                printf '%s\n' "$FINAL_OUTPUT_DIR/clip.mkv"
                if [[ $fault == replaced* ]]; then
                    mv -- metadata/published-path held
                    cp -- held metadata/published-path
                fi
                DOWNLOAD_STATUS=0
                if [[ $fault == *close ]]; then
                    # A POSIX shell cannot override the special builtin exec.
                    command() {
                        if [[ $# == 1 && $1 == exec && ${FUNCNAME[1]} == close_supervised_capture ]]; then
                            printf '%s\n' "$DOWNLOAD_STATUS" >close-attempt
                            return 1
                        fi
                        builtin command "$@"
                    }
                fi
            }
            normalize_path_record() { exit 91; }
        fi
        validate_and_publish_result ;;
esac
exit 86
'''
        events = (b'YTDLP_POSTPROCESS|started|MediaValidation\nYTDLP_POSTPROCESS|finished|MediaValidation\n'
                  b'YTDLP_POSTPROCESS|started|MediaPublication\nYTDLP_POSTPROCESS|error|MediaPublication\n')
        refusal = b'unable to open the private media publication record.'
        for stage, fault, status, message, output in (
            ('runtime', '', 70, b'unable to open the private runtime attestation file.', b'admitted\n'),
            ('plan', '', 13, b'unable to open the private transfer plan.', b''),
            ('publish', 'directory', 73, refusal, events),
            ('publish', 'moved', 73, refusal, events),
            ('publish', 'alias', 73, refusal, events),
            ('publish', 'dangling', 73, refusal, events),
            ('publish', 'replaced', 73, b'unable to record the published media destination.', events),
            ('publish', 'replaced-close', 73, b'unable to record the published media destination.', events),
            ('publish', 'close', 74, b'unable to publish the final media safely (status 74).', events),
        ):
            with self.subTest(stage=stage, fault=fault), tempfile.TemporaryDirectory() as work:
                root = Path(work).resolve()
                (root / 'engine').write_text(source.removesuffix('main "$@"\n'), encoding='utf-8')
                media = root / 'clip.mkv'
                media.write_bytes(b'preserve')
                original = media.stat()
                receipt = root / 'metadata' / 'published-path'
                if stage == 'publish':
                    receipt.parent.mkdir(mode=0o700)
                    if fault == 'directory':
                        receipt.mkdir()
                    elif fault == 'alias':
                        receipt.hardlink_to(media)
                    elif fault == 'dangling':
                        receipt.symlink_to(root / 'missing')
                result = subprocess.run(['bash', '-c', actor, 'fixture', stage, str(PROJECT), fault, mode], cwd=root,
                                        stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
                self.assertTrue(os.path.samestat(original, media.stat()))
                self.assertEqual(media.read_bytes(), b'preserve')
                self.assertNotIn('missing', os.listdir(root))
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertEqual(result.stdout, output)
                self.assertIn(b'Error: ' + message + b'\n', result.stderr)
                if stage == 'publish':
                    self.assertEqual(b'sweep vetoed\n' in result.stderr, fault not in ('close', 'moved'))
                    self.assertEqual((root / 'record').read_bytes(), os.fsencode(media) + b'\n')
                    if fault.endswith('close'):
                        expected = b'0\n' if fault == 'close' else b'73\n'
                        self.assertEqual((root / 'close-attempt').read_bytes(), expected)
                        self.assertIn(b'Warning: unable to close the private command output.\n', result.stderr)
                    if fault.startswith('replaced'):
                        held = (root / 'held').stat()
                        self.assertEqual((root / 'created').read_bytes(), f'{held.st_dev}:{held.st_ino}\n'.encode())
                        self.assertFalse(os.path.samestat(held, receipt.stat()))
                        self.assertEqual(receipt.read_bytes(), os.fsencode(root / 'destination/clip.mkv') + b'\n')
                    else:
                        self.assertIn(b'local recovery location before use: ' + os.fsencode(media), result.stderr)
                        if fault == 'close':
                            self.assertFalse(os.path.lexists(receipt))
                        elif fault == 'directory':
                            self.assertTrue(receipt.is_dir())
                        elif fault == 'moved':
                            self.assertEqual(
                                result.stderr,
                                b'Error: ' + refusal + b'\nMedia passed validation before publication. '
                                b'Recheck the local recovery location before use: ' + os.fsencode(media) + b'\n',
                            )
                            self.assertFalse(os.path.lexists(receipt.parent))
                            self.assertEqual(os.listdir(root / 'held'), [])
                        elif fault == 'alias':
                            self.assertTrue(receipt.samefile(media))
                        else:
                            self.assertEqual(receipt.readlink(), root / 'missing')

    def test_unknown_option_does_not_repeat_an_attached_value(self):
        """A missing space after a short option must not turn its value into a diagnostic."""
        for argument, expected in (
                ('-xFixtureValue42', b'unknown option: -x'),
                ('-oFixtureValue42', b'unsupported option form: -o'),
                ('-maudio', b'unsupported option form: -m'),
                ('-m=FixtureValue42', b'unsupported option form: -m'),
                ('-hFixtureValue42', b'unsupported option form: -h'),
                ('-V=FixtureValue42', b'unsupported option form: -V'),
                ('-x=FixtureValue42', b'unknown option: -x'),
                ('--unknown=FixtureValue42', b'unknown option: --unknown'),
                ('-x/FixtureValue42', b'unknown option'),
                ('-o/a/FixtureValue42', b'unknown option'),
                ('--=FixtureValue42', b'unknown option: --'),
                ('-x', b'unknown option: -x'),
                ('--unknown', b'unknown option: --unknown')):
            with self.subTest(argument=argument):
                result = subprocess.run([str(PROJECT / 'download-video.sh'), argument],
                                        stdin=subprocess.DEVNULL, capture_output=True, timeout=5,
                                        check=False)
                self.assertEqual((result.returncode, result.stdout), (2, b''))
                self.assertNotIn(b'FixtureValue42', result.stderr)
                self.assertEqual(result.stderr.splitlines()[0], b'Error: ' + expected)

    def test_primary_status_survives_diagnostic_write_failure(self):
        # Load the entry points without main. No download, update, graphical
        # action or package transaction is needed for these refusals.
        plan = """YTDLP_BIN=fixture YTDLP_BATCH_FILE_TMP=batch PRIVATE_ARIA2_PLAN=plan
YT_DLP_OPTIONS=()
run_supervised_ytdlp() {
    [[ $1 == fixture && $2 == --skip-download && $5 == --ffmpeg-location && $7 == --batch-file && $8 == batch ]] || exit 81
    DOWNLOAD_STATUS=39
}
plan_selected_transport"""
        validation = """PATH_RECORD_FD_PATH=record MACHINE_PROGRESS=false MODE=video
printf 'foreign\\n' >record
validate_final_media_file() {
    [[ $1 == foreign && $2 == video ]] || exit 81
    FINAL_MEDIA_VALIDATION_REASON=missing-audio
    return 1
}
validate_and_publish_result"""
        changed = """HLS_REMUX_TMP=foreign HLS_REMUX_TMP_IDENTITY=0:0
exec {HLS_REMUX_FD}<foreign
HLS_REMUX_FD_PATH=/proc/$BASHPID/fd/$HLS_REMUX_FD
opened=$HLS_REMUX_FD_PATH
preserve_verified_hls_remux
[[ $MEDIA_WORKSPACE_CLEANUP_SAFE == false && -z $HLS_REMUX_TMP && -z $HLS_REMUX_TMP_IDENTITY ]] || exit 82
[[ -z $HLS_REMUX_FD && -z $HLS_REMUX_FD_PATH && ! -e $opened ]] || exit 83
exit 13"""
        source_changed = """HLS_SOURCE_TO_CLEAN=foreign HLS_SOURCE_TO_CLEAN_IDENTITY=0:0
remove_repaired_hls_source
[[ $MEDIA_WORKSPACE_CLEANUP_SAFE == false && -z $HLS_SOURCE_TO_CLEAN && -z $HLS_SOURCE_TO_CLEAN_IDENTITY ]] || exit 82
exit 0"""
        probe = """validate_active_runtimes() { validate_ytdlp /usr/bin/true; }
run_ytdlp_probe() {
    [[ $# == 3 && $1 == version_output && $2 == /usr/bin/true && $3 == --version ]] || exit 81
    printf 'probe reached\\n' >&3
    printf -v "$1" '%s' 'probe detail'
    return 17
}
require_runtime 3>&1
exit $?"""
        runtime_exit = """RUNTIME_TEMP_PATHS[work]=foreign
RUNTIME_TEMP_IDENTITIES[work]=0:0
trap cleanup_runtime_manager EXIT
exit 75"""
        lock_open = """LOCK_FILE=foreign/update.lock
acquire_runtime_lock
exit $?"""
        # Move the checked file after stat so that the open fails even
        # when this test runs as root. No permission assumptions or sleeps.
        vanish = r"""exec 3>&1
stat() {
    command stat "$@" || return 81
    if [[ ${!#} == "$displaced" ]]; then
        command mv -- "$displaced" moved || exit 82
        printf 'moved\n' >&3
    fi
}
"""
        journal_open = vanish + r"""YTDLP_ROOT=$PWD DENO_ROOT=$PWD
displaced=$PWD/.activation-journal
printf 'old=-\nprevious=-\nnew=1\n' >"$displaced" || exit 83
acquire_runtime_lock_or_use_active() { printf -v "$1" true; }
component_path() { exit 84; }
update_runtime
exit $?"""
        marker_open = vanish + r"""base=$PWD/marker-data
displaced=$base/$APP_ID/$MARKER_NAME
mkdir -p -- "$base/$APP_ID" || exit 85
printf '/unused\n' >"$displaced" || exit 86
discover_cleanup_data_homes "$PWD" "$base" found
[[ ${#found[@]} == 1 && ${found[0]} == "$base" ]] || exit 87
printf 'continued\n'
exit 0"""
        staged_unsigned = r"""create_root_stage() { ROOT_APPLICATION_STAGE=synthetic; }
stage_root_file() { printf -v "$4" '%s' "$3"; }
validate_rpm_identity() { [[ $1 == application.rpm ]] || exit 88; }
run_root() {
    [[ $1 == rpm && $2 == -qp && ${!#} == application.rpm ]] || exit 89
    printf 'inspected\n' >&3
    printf 'unsigned\n'
}
remove_root_stage() { [[ $1 == synthetic ]] || exit 90; printf 'stage checked\n'; }
exec 3>&1
trap cleanup EXIT
"""
        changed_signature = staged_unsigned + 'prepare_application_rpm fixture key signed true'
        unsigned = staged_unsigned + 'prepare_application_rpm fixture key unsigned true\nexit 0'
        installer_exit = """remove_root_stage() { [[ $1 == synthetic ]] || exit 81; printf 'stage checked\\n'; return 1; }
ROOT_APPLICATION_STAGE=synthetic
trap cleanup EXIT
exit 73"""
        dialog = """run_zenity_capture() { ZENITY_STATUS=1; printf 'dialog failed\\n'; }
show_error fixture
exit 73"""
        diagnostic = """resolve_viewable_diagnostic() { printf -v "$1" '%s' safe; }
run_zenity_capture() { ZENITY_STATUS=5; printf 'dialog failed\\n'; }
show_diagnostic_dialog test fixture retained root file
exit 74"""
        settings = """LAST_OUTPUT_DIR=$PWD
select_url() { [[ $# == 1 && $1 == URL ]] || exit 80; printf -v "$1" '%s' fixture; }
url_is_youtube() { [[ $# == 1 && $1 == fixture ]] || exit 81; return 1; }
select_profile() { [[ $# == 2 && $1 == PROFILE && $2 == false ]] || exit 82; printf -v "$1" '%s' video; }
select_output_dir() { [[ $# == 2 && $1 == OUTPUT_DIR && $2 == "$PWD" ]] || exit 83; printf -v "$1" '%s' "$PWD"; }
save_settings() {
    [[ $# == 2 && $1 == "$PWD" && $2 == video && $SIGNAL_REGISTRATION_ACTIVE == true ]] || exit 84
    printf 'settings refused\\n'
    return 1
}
collect_download_request
[[ $SIGNAL_REGISTRATION_ACTIVE == false ]] || exit 85
printf 'continued\\n'
exit 0"""
        pruning = """validate_private_state_directory() {
    [[ $# == 1 && $1 == resolved_state ]] || exit 81
    printf 'pruning refused\\n'
    return 1
}
prune_old_logs
printf 'continued\\n'
exit 0"""
        vanished_log = r"""printf 'log\n' >admitted
initialize_progress_state() {
    [[ $LOG_FILE == admitted && -f $LOG_FILE ]] || exit 81
    mv -- admitted vanished || exit 82
    printf 'log moved\n'
}
main admitted 1 result video ."""
        posix_vanished_log = 'set -o posix\n' + vanished_log
        vanished_result = r"""printf 'log\n' >progress
printf '%s\n' "$PWD/foreign" >receipt
process_is_running() { return 1; }
stat() {
    [[ $# == 4 && $1 == -Lc && $2 == %s && $3 == -- && $4 == receipt ]] || exit 81
    command stat "$@" && mv -- receipt moved-result
}
main progress 1 receipt video .
exit 0"""
        failed_result = r"""printf 'log\n' >progress
printf '%s\n' "$PWD/foreign" >receipt
process_is_running() { return 1; }
read() {
    local status=0
    builtin read "$@" || status=$?
    if [[ $status == 1 && /dev/stdin -ef $PWD/receipt ]]; then
        printf 'read reached\n' >read-marker
        printf 'receipt fault\n' >&2 || exit 84
        return 74
    fi
    return "$status"
}
main progress 1 receipt video .
exit 0"""
        staging_platform = r"""grep() {
    [[ $# == 3 && $1 == -Eqx && $2 == 'ID=(fedora|"fedora")' && $3 == /etc/os-release ]] || exit 81
    printf 'platform probe\n'
    return 1
}
require_install_tree_commands"""
        staging_tool = r"""exec 3>&1
command() {
    if [[ $# == 2 && $1 == -v && $2 == install ]]; then
        printf 'install probe\n' >&3
        return 1
    fi
    builtin command "$@"
}
require_install_tree_commands"""
        cases = (
            ('progress-monitor.sh', 'main', 2,
             b'Usage: actor LOG_FILE WORKER_PID RESULT_FILE PROFILE OUTPUT_DIR [WORKER_START_TIME]\n'),
            ('progress-monitor.sh', 'main input 1 result video . 1_2', 2, b'Error: invalid worker start time.\n'),
            ('progress-monitor.sh', 'main input 1 result video . 012345', 2, b'Error: invalid worker start time.\n'),
            ('packaging/install-tree.sh', 'main', 2, b'Usage: actor DESTDIR VERSION PRIVATE_DIR\n'),
            ('packaging/install-tree.sh', 'main / 1.0.0 /usr/lib/app', 2,
             b'Error: DESTDIR must be an absolute canonical staging path.\n'),
            ('packaging/install-tree.sh', 'main "$PWD/stage" 1.0.0 /opt/app', 2, b'Error: invalid PRIVATE_DIR.\n'),
            ('packaging/install-tree.sh', 'main "$PWD/stage" invalid /usr/lib/app', 2, b'Error: invalid version.\n'),
            ('packaging/install-tree.sh', staging_platform, 69,
             b'Error: staging requires Fedora 45 x86_64.\n'),
            ('packaging/install-tree.sh', staging_tool, 127, b'Error: required command is absent: install\n'),
            ('packaging/install-tree.sh', 'PROJECT_DIR=$PWD\nvalidate_packaging_inputs', 66,
             b'Error: required packaging input is absent: src/download-video.sh\n'),
            ('progress-monitor.sh', 'main foreign 1 result video missing', 2,
             b'Error: invalid output directory: missing\n'),
            ('progress-monitor.sh', 'main foreign 0 result video .', 2, b'Error: invalid worker PID: 0\n'),
            ('progress-monitor.sh', 'main foreign 1 result invalid .', 2, b'Error: invalid profile: invalid\n'),
            ('progress-monitor.sh', 'main missing 1 result video .', 66,
             b'Error: progress log is missing or unreadable: missing\n'),
            ('progress-monitor.sh', vanished_log, 66, b'Error: unable to open progress log: admitted\n'),
            ('progress-monitor.sh', posix_vanished_log, 66, b'Error: unable to open progress log: admitted\n'),
            ('progress-monitor.sh', vanished_result, 0, b'Error: unable to open the download result.\n'),
            ('progress-monitor.sh', failed_result, 0, b'receipt fault\n'),
            ('download-video.sh', plan, 39, b'Download failed during format planning with exit code 39.\n'),
            ('download-video.sh', 'DOWNLOAD_STATUS=143\nfinalize_download', 143, b'Download failed with exit code 143.\n'),
            ('download-video.sh', 'MACHINE_PROGRESS=false\nvalidate_hls_duration_parity 4000000 3000000 foreign', 65,
             b'Source duration: 4000000 us; remuxed duration: 3000000 us; allowed loss: 500000 us.\n'),
            ('download-video.sh', validation, 65, b'Media validation reason: missing-audio\n'),
            ('download-video.sh', changed, 13, b'Warning: unable to confirm the temporary MKV remux. It may have been renamed in the same directory.\n'
             b'Last known path (verify before use): foreign\n'),
            ('download-video.sh', source_changed, 0, b'Warning: preserving a changed remux source: foreign\n'),
            ('download-video.sh', 'parse_arguments --mode', 2, b'Error: option --mode requires a value.\n'),
            ('download-video.sh', 'parse_arguments --unknown', 2, b'Error: unknown option: --unknown\n'),
            ('download-video.sh', 'parse_arguments; resolve_requested_url', 2, b'Error: a video URL is required.\n'),
            ('download-video.sh', 'parse_arguments a b; resolve_requested_url', 2, b'Error: exactly one video URL is required.\n'),
            ('download-video.sh', 'is_supported_download_platform() { return 0; }\nPATH=/nonexistent\ninitialize_runtime_dependencies',
             127, b'Error: required command "aria2c" was not found.\n'),
            ('runtime-manager.sh', 'main prepare', 2,
             b'Error: prepare requires exactly one action: update or require.\n'),
            ('runtime-manager.sh', 'main unknown', 2, b'Usage: actor '),
            ('runtime-manager.sh', probe, 69, b'probe detail\n'),
            ('runtime-manager.sh', lock_open, 73, b'Error: unable to open the runtime update lock.\n'),
            ('runtime-manager.sh', journal_open, 1, b'Error: unable to recover an interrupted runtime activation.\n'),
            ('packaging/package-user-cleanup.sh', marker_open, 0,
             b'Warning: ignoring invalid or multi-line runtime location marker: '),
            ('install-fedora.sh', changed_signature, 65,
             b'Error: RPM signature state changed while entering root-owned staging.\n'),
            ('install-fedora.sh', unsigned, 0, b'Warning: installing an explicitly allowed unsigned development RPM; '
                                               b'OpenPGP verification is disabled for this transaction.\n'),
            ('runtime-manager.sh', runtime_exit, 75, b'Warning: preserving an identity-changed runtime temporary path: foreign\n'),
            ('install-fedora.sh', 'initialize_fedora_paths missing.rpm ignored', 66, b'Error: RPM not found: missing.rpm\n'),
            ('install-fedora.sh', 'parse_fedora_arguments allow rpm', 2, b'Usage:\n'),
            ('install-fedora.sh', installer_exit, 73, b'Warning: unable to remove root-owned application staging: synthetic\n'),
            ('download-video-gui.sh', dialog, 73, b'Error: fixture\n'),
            ('download-video-gui.sh', diagnostic, 74, b'Warning: the diagnostic dialog could not be displayed.\n'),
            ('download-video-gui.sh', settings, 0, b'Warning: GUI settings could not be saved.\n'),
            ('download-video-gui.sh', pruning, 0, b'Warning: refusing to prune an untrusted state directory.\n'),
            ('download-video-gui.sh', 'is_supported_gui_platform() { return 1; }\nmain', 69,
             b'Error: the GUI requires Fedora 45 x86_64.\n'),
            ('download-video-gui.sh', 'PATH=/nonexistent\ninitialize_gui_environment', 127,
             b'Error: required command "mktemp" was not found.\n'),
        )

        def run_actor(directory, program, *args, stdout=subprocess.PIPE, stderr=subprocess.PIPE):
            return subprocess.run(['/usr/bin/bash', '-c', program, 'actor', *args], cwd=directory,
                                  stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, timeout=5, check=False)

        with tempfile.TemporaryDirectory() as root, ExitStack() as stack:
            full = stack.enter_context(open('/dev/full', 'wb', buffering=0))
            reader, writer = os.pipe()
            stack.callback(os.close, writer)
            os.close(reader)
            sinks = (('normal', subprocess.PIPE), ('closed', subprocess.PIPE),
                     ('full', full), ('broken-pipe', writer))
            foreign = Path(root) / 'foreign'
            foreign.write_bytes(b'preserve')
            original = foreign.lstat()
            for filename, code, expected, message in cases:
                base = PROJECT.parent if filename.startswith('packaging/') else PROJECT
                source = (base / filename).read_text(encoding='utf-8')
                self.assertTrue(source.endswith('main "$@"\n'))
                (Path(root) / 'definitions').write_text(source.removesuffix('main "$@"\n'), encoding='utf-8')
                for sink, target in sinks:
                    label = code.splitlines()[0]
                    if code in (changed_signature, unsigned):
                        label = 'signature mismatch' if code == changed_signature else 'unsigned development'
                    with self.subTest(script=filename, path=label, sink=sink):
                        actor = 'source ./definitions\nprintf "ready\\n"\n'
                        if sink == 'closed':
                            actor += 'exec 2>&-\n'
                        result = run_actor(root, actor + code + '\nexit 91', stderr=target)
                        markers = b'ready\n'
                        if code in (vanished_log, posix_vanished_log):
                            markers += b'log moved\n'
                            self.assertEqual((Path(root) / 'vanished').read_bytes(), b'log\n')
                            self.assertFalse(os.path.lexists(Path(root) / 'admitted'))
                            (Path(root) / 'vanished').unlink()
                        elif code in (vanished_result, failed_result):
                            markers += (b'1\n# Analyzing the webpage...\n'
                                        b'1\n# Download ended before the final file was confirmed.\n')
                            receipt = Path(root) / 'receipt'
                            if code == vanished_result:
                                moved = Path(root) / 'moved-result'
                                self.assertEqual(moved.read_bytes(), os.fsencode(f'{foreign}\n'))
                                self.assertFalse(os.path.lexists(receipt))
                                moved.unlink()
                            else:
                                marker = Path(root) / 'read-marker'
                                self.assertEqual(marker.read_bytes(), b'read reached\n')
                                self.assertEqual(receipt.read_bytes(), os.fsencode(f'{foreign}\n'))
                                marker.unlink()
                                receipt.unlink()
                        elif code in (dialog, diagnostic):
                            markers += b'dialog failed\n'
                        elif code == settings:
                            markers += b'settings refused\ncontinued\n'
                        elif code == pruning:
                            markers += b'pruning refused\ncontinued\n'
                        elif code == installer_exit:
                            markers += b'stage checked\n'
                        elif code in (changed_signature, unsigned):
                            markers += b'inspected\nstage checked\n'
                        elif code in (journal_open, marker_open):
                            markers += b'moved\n'
                            if code == marker_open:
                                markers += b'continued\n'
                            moved = Path(root) / 'moved'
                            data = b'/unused\n' if code == marker_open else b'old=-\nprevious=-\nnew=1\n'
                            self.assertEqual(moved.read_bytes(), data)
                            moved.unlink()
                        elif code == probe:
                            markers += b'probe reached\n'
                        elif code == staging_platform:
                            markers += b'platform probe\n'
                        elif code == staging_tool:
                            markers += b'install probe\n'
                        self.assertEqual(result.stdout, markers)
                        if sink == 'normal':
                            if filename in ('progress-monitor.sh', 'packaging/install-tree.sh') or code in (
                                    changed_signature, unsigned, changed):
                                self.assertEqual(result.stderr, message)
                            elif message.startswith(b'Usage:'):
                                self.assertTrue(result.stderr.startswith(message), result.stderr)
                            elif code == marker_open:
                                self.assertIn(message, result.stderr)
                            else:
                                # realpath can print its own localized diagnostic first.
                                self.assertIn(message, result.stderr.splitlines(keepends=True))
                            if code == plan:
                                self.assertIn(b'[ENGINE_PLAN]', result.stderr)
                            if expected == 143:
                                self.assertNotIn(b'[ENGINE_DOWNLOAD]', result.stderr)
                            if code == validation:
                                self.assertIn(b'[MEDIA_VALIDATION]', result.stderr)
                            if code == diagnostic:
                                self.assertIn(b'Error: fixture\n', result.stderr.splitlines(keepends=True))
                            if code.endswith('resolve_requested_url') or code == 'parse_arguments --unknown':
                                self.assertIn(b'Usage:\n', result.stderr.splitlines(keepends=True))
                            if expected == 127 and code != staging_tool:
                                self.assertIn(b'[DEPENDENCY_MISSING]', result.stderr)
                        status = 74 if code == unsigned and sink != 'normal' else expected
                        self.assertEqual(result.returncode, status)
                        self.assertTrue(os.path.samestat(original, foreign.lstat()))
                        self.assertEqual(foreign.read_bytes(), b'preserve')

            # A failed progress record must not let EXIT discard a verified
            # remux after the final destination has become occupied.
            engine = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
            self.assertTrue(engine.endswith('main "$@"\n'))
            (Path(root) / 'definitions').write_text(engine.removesuffix('main "$@"\n'), encoding='utf-8')
            actor = r'''source ../definitions
MACHINE_PROGRESS=true
HLS_REMUX_TMP="$PWD/.yt-dlp-remux.candidate.mkv"
get_path_identity HLS_REMUX_TMP_IDENTITY "$HLS_REMUX_TMP" regular-file || exit 81
exec {HLS_REMUX_FD}<"$HLS_REMUX_TMP"
HLS_REMUX_FD_PATH=/proc/$BASHPID/fd/$HLS_REMUX_FD
get_path_identity initial source regular-file || exit 82
hls_remux_temp_identity_matches || exit 83
trap cleanup EXIT
if [[ $1 == closed ]]; then exec 1>&-; fi
publish_hls_remux_result source ../foreign "$initial"
exit 91
'''
            for sink, target in sinks:
                with self.subTest(progress=sink):
                    work = Path(root) / sink
                    work.mkdir()
                    source_path = work / 'source'
                    source_path.write_bytes(b'repaired')
                    repaired = source_path.lstat()
                    remux = work / '.yt-dlp-remux.candidate.mkv'
                    remux.write_bytes(b'verified')
                    verified = remux.lstat()
                    result = run_actor(work, actor, sink, stdout=target)
                    self.assertEqual(result.returncode, 13, result.stderr)
                    self.assertIn(b'the final MKV appeared during publication', result.stderr)
                    if sink == 'normal':
                        self.assertEqual(result.stdout, b'YTDLP_POSTPROCESS|error|FFmpegVideoRemuxer\n')
                    kept = work / '.yt-dlp-retained-remux.candidate.mkv'
                    self.assertTrue(os.path.samestat(verified, kept.lstat()))
                    self.assertEqual(kept.read_bytes(), b'verified')
                    self.assertFalse(os.path.lexists(remux))
                    self.assertTrue(os.path.samestat(repaired, source_path.lstat()))
                    self.assertEqual(source_path.read_bytes(), b'repaired')
                    self.assertTrue(os.path.samestat(original, foreign.lstat()))
                    self.assertEqual(foreign.read_bytes(), b'preserve')


class WorkspaceCleanupTests(unittest.TestCase):
    def test_exit_preserves_ordered_media_path_identity_pairs(self):
        engine = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(engine.endswith('main "$@"\n'))
        actor = r'''
MEDIA_WORKSPACE=work
MEDIA_WORKSPACE_IDENTITY=7:1
MEDIA_RETAINED_PATHS=([1]='work/first clip.ts' [4]='work/second.mkv')
MEDIA_RETAINED_IDENTITIES=([1]=7:2 [4]=7:3)
MEDIA_RETAINED_PATH='work/final clip.mkv'
MEDIA_RETAINED_IDENTITY=7:4
PRIVATE_ARIA2_HELPER=fixture
python3() { printf '%s\0' "$@" >>request; }
trap cleanup EXIT
exit 73
'''
        with tempfile.TemporaryDirectory() as work:
            script = engine.removesuffix('main "$@"\n') + actor
            result = subprocess.run(['bash', '-s'], input=script.encode(), cwd=work,
                                    capture_output=True, timeout=5)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (73, b'', b''))
            expected = ['-I', '-B', 'fixture', 'cleanup-workspace', '--path', 'work', '--identity', '7:1',
                        '--keep', 'work/first clip.ts', '--keep-identity', '7:2',
                        '--keep', 'work/second.mkv', '--keep-identity', '7:3',
                        '--keep', 'work/final clip.mkv', '--keep-identity', '7:4']
            self.assertEqual((Path(work) / 'request').read_bytes(), b''.join(x.encode() + b'\0' for x in expected))

    def test_exit_respects_staging_and_media_handoff(self):
        engine = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(engine.endswith('main "$@"\n'))
        actor = r'''
PRIVATE_ARIA2_HELPER=$1
MEDIA_WORKSPACE=$PWD/media
OUTPUT_DIR=$MEDIA_WORKSPACE
PRIVATE_ARIA2_STAGING=$MEDIA_WORKSPACE/.yt-dlp-aria2.ABCDef12
get_path_identity MEDIA_WORKSPACE_IDENTITY "$MEDIA_WORKSPACE" directory
get_path_identity PRIVATE_ARIA2_STAGING_IDENTITY "$PRIVATE_ARIA2_STAGING" directory
MEDIA_WORKSPACE_HANDOFF_PENDING=$2
trap cleanup EXIT
exit 130
'''
        script = engine.removesuffix('main "$@"\n') + actor
        for case in ('unknown', 'clean', 'pending'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as work:
                media = Path(work).resolve() / 'media'
                media.mkdir(mode=0o700)
                staging = media / '.yt-dlp-aria2.ABCDef12'
                staging.mkdir(mode=0o700)
                marker = staging / '.yt-dlp-aria2-owner-v1'
                marker.write_bytes(b'yt-dlp-aria2-private-staging-v1\n')
                marker.chmod(0o600)
                witness = staging / 'notes.txt'
                if case == 'unknown':
                    witness.write_bytes(b'keep me')
                    witness.chmod(0o600)
                    original = witness.stat()
                pending = 'true' if case == 'pending' else 'false'
                result = subprocess.run(['bash', '-s', '--', str(HELPER), pending], input=script.encode(),
                                        cwd=work, capture_output=True, timeout=5)
                self.assertEqual((result.returncode, result.stdout), (130, b''), result.stderr)
                if case == 'unknown':
                    self.assertTrue(witness.is_file())
                    self.assertTrue(os.path.samestat(original, witness.stat()))
                    self.assertEqual(witness.read_bytes(), b'keep me')
                    self.assertEqual(result.stderr, b'Warning: preserving ambiguous active private aria2 '
                                     b'staging directory: .yt-dlp-aria2.ABCDef12\n')
                elif case == 'pending':
                    self.assertFalse(staging.exists())
                    self.assertTrue(media.is_dir())
                    self.assertEqual(result.stderr, b'Warning: preserving local media for inspection: '
                                     + os.fsencode(media) + b'\nCheck the destination for a completed download. '
                                     b'These working files will not be resumed or published automatically.\n')
                else:
                    self.assertFalse(media.exists())
                    self.assertEqual(result.stderr, b'')

    def test_publication_interruption_keeps_cleanup_warning(self):
        """A warning raised by EXIT must survive cancellation inside receipt creation."""
        engine = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(engine.endswith('main "$@"\n'))
        actor = r'''
MODE=video
MACHINE_PROGRESS=false
MEDIA_WORKSPACE=$PWD/work
PRIVATE_ARIA2_METADATA=$PWD/meta
PRIVATE_ARIA2_HELPER=fixture
PATH_RECORD_FD_PATH=record
get_path_identity MEDIA_WORKSPACE_IDENTITY "$MEDIA_WORKSPACE" directory || exit 81
trap cleanup EXIT
validate_final_media_file() { return 0; }
python3() {
    [[ $4 == cleanup-workspace ]] || exit 83
    [[ $6 != "$MEDIA_WORKSPACE" ]]
}
get_path_identity() {
    if [[ $1 == created_identity && $2 == "$PRIVATE_ARIA2_METADATA/published-path" ]]; then
        [[ -f $2 ]] || exit 82
        request_shutdown TERM 143
    fi
    printf -v "$1" '%s' "$(stat -c '%d:%i' -- "$2")"
}
run_supervised_command() { exit 84; }
validate_and_publish_result
exit 85
'''
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            (root / 'work').mkdir()
            (root / 'meta').mkdir()
            media = root / 'work/clip.mkv'
            media.write_bytes(b'local')
            (root / 'record').write_bytes(os.fsencode(media) + b'\n')
            script = engine.removesuffix('main "$@"\n') + actor
            result = subprocess.run(['bash', '-s'], input=script.encode(), cwd=root,
                                    capture_output=True, timeout=5)
            self.assertEqual((result.returncode, result.stdout), (143, b''), result.stderr)
            # The interrupted creation leaves the publication receipt unauthenticated.
            expected = (b'Warning: preserving ambiguous private aria2 authentication metadata: meta\n'
                        b'Warning: local media workspace cleanup was incomplete: ' + os.fsencode(media.parent) + b'\n')
            self.assertEqual(result.stderr, expected)
            self.assertEqual(media.read_bytes(), b'local')

    def test_remux_duration_interruption_keeps_cleanup_warning(self):
        """Suppress tool diagnostics without redirecting the engine's EXIT trap."""
        engine = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(engine.endswith('main "$@"\n'))
        actor = r'''
PATH_RECORD_FD_PATH=record
PRIVATE_ARIA2_METADATA=$PWD
PROCESS_SUPERVISOR=fixture
MACHINE_PROGRESS=false
trap cleanup EXIT
stop_download_worker() { return 1; }
run_supervised_command() {
    DOWNLOAD_STATUS=0
    if [[ $1 == ffmpeg ]]; then
        [[ $stage == final && ${!#} == "$HLS_REMUX_TMP" ]] || exit 81
        printf 'remux' >"$HLS_REMUX_TMP"
        return 0
    fi
    [[ $1 == python3 && ${10} == ffprobe ]] || exit 82
    printf 'external diagnostic\n' >&2
    if [[ ${!#} == "$PWD/clip.ts" && $stage == final ]]; then
        printf '1.000000\n'
        return 0
    fi
    [[ $stage == source && ${!#} == "$PWD/clip.ts" ||
        $stage == final && -n $HLS_REMUX_TMP && ${!#} == "$HLS_REMUX_TMP" ]] || exit 83
    DOWNLOAD_WORKER_PID=fixture
    REQUESTED_EXIT_STATUS=143
}
remux_hls_result
exit 84
'''
        for stage in ('source', 'final'):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as work:
                root = Path(work).resolve()
                (root / 'clip.ts').write_bytes(b'source')
                (root / 'record').write_bytes(os.fsencode(root / 'clip.ts') + b'\n')
                script = engine.removesuffix('main "$@"\n') + f'stage={stage}\n' + actor
                result = subprocess.run(['bash', '-s'], input=script.encode(), cwd=root,
                                        capture_output=True, timeout=5)
                self.assertEqual((result.returncode, result.stdout), (143, b''), result.stderr)
                self.assertEqual(result.stderr, b'Warning: command shutdown could not be confirmed; '
                                                b'preserving active temporary files.\n')
                self.assertEqual((root / 'clip.ts').read_bytes(), b'source')
                self.assertFalse((root / 'clip.mkv').exists())

    def test_remux_publication_unconfirmed_name(self):
        """A command can fail after moving the verified remux to a different name."""
        engine = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(engine.endswith('main "$@"\n'))
        actor = r'''
MACHINE_PROGRESS=true
HLS_REMUX_TMP=$PWD/.yt-dlp-remux.ABC12345.mkv
PATH_RECORD_FD_PATH=$PWD/record
get_path_identity initial source regular-file
get_path_identity HLS_REMUX_TMP_IDENTITY "$HLS_REMUX_TMP" regular-file
exec {HLS_REMUX_FD}<"$HLS_REMUX_TMP"
HLS_REMUX_FD_PATH=/proc/$BASHPID/fd/$HLS_REMUX_FD
ln() { return 17; }
mv() {
    [[ $# == 4 && $1 == -nT && $2 == -- && $3 == "$HLS_REMUX_TMP" && $4 == "$PWD/$target" ]] || exit 81
    command mv "$@" || exit 82
    [[ $fault == stat ]] || return 17
}
stat() {
    if [[ $fault == stat && $# == 4 && $1 == -c && $2 == %d:%i && $4 == "$PWD/final" ]]; then
        return 17
    fi
    command stat "$@"
}
publish_hls_remux_result source "$PWD/final" "$initial"
'''
        for fault, target in (('retain', '.yt-dlp-retained-remux.ABC12345.mkv'),
                              ('move', 'final'), ('stat', 'final')):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                (root / 'source').write_bytes(b'source')
                (root / 'record').write_bytes(b'old')
                if fault == 'retain':
                    (root / 'final').write_bytes(b'neighbour')
                remux = root / '.yt-dlp-remux.ABC12345.mkv'
                remux.write_bytes(b'verified')
                before = remux.lstat()
                result = subprocess.run(['bash', '-s'], cwd=root, capture_output=True, timeout=5,
                                        input=(engine.removesuffix('main "$@"\n') +
                                               f'fault={fault} target={target}\n' + actor).encode())
                self.assertEqual(result.returncode, 13, result.stderr)
                self.assertEqual(result.stdout, b'YTDLP_POSTPROCESS|error|FFmpegVideoRemuxer\n')
                self.assertFalse(os.path.lexists(remux))
                self.assertTrue(os.path.samestat(before, (root / target).lstat()))
                self.assertEqual((root / target).read_bytes(), b'verified')
                self.assertEqual((root / 'record').read_bytes(), b'old')
                self.assertEqual((root / 'source').read_bytes(), b'source')
                if fault == 'retain':
                    self.assertEqual((root / 'final').read_bytes(), b'neighbour')
                kind = b'retained' if fault == 'retain' else b'temporary'
                warning = (b'Warning: unable to confirm the ' + kind + b' MKV remux. '
                           b'It may have been renamed in the same directory.\n'
                           b'Last known path (verify before use): ' + os.fsencode(remux) + b'\n')
                self.assertTrue(result.stderr.endswith(warning), result.stderr)
                if fault == 'stat':
                    self.assertIn(b'unable to confirm the final MKV identity during publication.', result.stderr)
                if fault == 'move':
                    self.assertIn(b'unable to confirm publication of the final MKV.', result.stderr)

    def test_publication_fallback_rechecks_parent_after_link_refusal(self):
        """Neither fallback may move a file on stale directory evidence."""
        engine = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(engine.endswith('main "$@"\n'))
        actor = r'''
MODE=video
MACHINE_PROGRESS=false
refused=false
trap cleanup EXIT
ln() {
    [[ $# == 4 && $1 == -LT && $2 == -- && $3 == "$descriptor" && $4 == "$PWD/final" ]] || exit 81
    refused=true
    printf 'link refused\n'
    return 1
}
stat() {
    if [[ $refused == true && $# == 4 && $1 == -c && $3 == -- && $4 == "$PWD" ]]; then
        if [[ $2 == %d:%i && $fault == changed ]]; then
            printf 'changed\n' >>observed || exit 82
            printf '0:0\n'
            return 0
        elif [[ $2 == "$fault" ]]; then
            printf '%s\n' "$fault" >>observed || exit 82
            return 1
        fi
    fi
    command stat "$@"
}
mv() { exit 83; }
if [[ $route == remux ]]; then
    HLS_REMUX_TMP="$PWD/.yt-dlp-remux.candidate.mkv"
    get_path_identity HLS_REMUX_TMP_IDENTITY "$HLS_REMUX_TMP" regular-file || exit 84
    exec {HLS_REMUX_FD}<"$HLS_REMUX_TMP"
    HLS_REMUX_FD_PATH=/proc/$BASHPID/fd/$HLS_REMUX_FD
    descriptor=$HLS_REMUX_FD_PATH
    get_path_identity initial source regular-file || exit 85
    publish_hls_remux_result source "$PWD/final" "$initial"
else
    RESULT_FILE_PARENT=$PWD
    RESULT_FILE="$PWD/final"
    get_path_identity RESULT_FILE_PARENT_IDENTITY "$PWD" directory || exit 86
    PATH_RECORD_TMP="$PWD/record"
    open_private_path_record "$PATH_RECORD_TMP" || exit 87
    descriptor=$PATH_RECORD_FD_PATH
    validate_final_media_file() { [[ $1 == "$PWD/source" && $2 == video ]]; }
    python3() { [[ $4 == share-media && $6 == "$PWD/source" ]]; }
    PRIVATE_ARIA2_HELPER=fixture
    RESOURCE_STATE_FILE=state
    validate_and_publish_result
fi
exit 88
'''
        for route, fault in (('remux', '%u:%a'), ('record', '%u:%a'), ('record', '%d:%i'), ('record', 'changed')):
            with self.subTest(route=route, fault=fault), tempfile.TemporaryDirectory() as work:
                root = Path(work).resolve()
                (root / 'source').write_bytes(b'repaired')
                (root / 'record').write_bytes(os.fsencode(root / 'source') + b'\n')
                remux = root / '.yt-dlp-remux.candidate.mkv'
                remux.write_bytes(b'verified')
                verified = remux.lstat()
                result = subprocess.run(['bash', '-s'], cwd=root, capture_output=True, timeout=5,
                                        input=(engine.removesuffix('main "$@"\n') +
                                               f'route={route} fault={fault}\n' + actor).encode())
                self.assertEqual(result.returncode, 13, result.stderr)
                self.assertEqual(result.stdout, b'link refused\n')
                self.assertIn(fault.encode(), (root / 'observed').read_bytes().splitlines())
                message = b'MKV remux directory' if route == 'remux' else b'result-file directory'
                self.assertIn(message + b' changed before fallback publication', result.stderr)
                self.assertNotIn('final', os.listdir(root))
                self.assertEqual((root / 'source').read_bytes(), b'repaired')
                if route == 'record':
                    self.assertNotIn('record', os.listdir(root))
                else:
                    self.assertTrue(os.path.samestat(verified, remux.lstat()))
                    self.assertEqual(remux.read_bytes(), b'verified')

    def test_remux_retention_handoff(self):
        """Preserve ambiguous allocations and complete keep pairs across shutdown."""
        engine = (PROJECT / 'download-video.sh').read_text(encoding='utf-8')
        self.assertTrue(engine.endswith('main "$@"\n'))
        actor = r'''source ../definitions
mode=$1
PRIVATE_ARIA2_HELPER=$2
MEDIA_WORKSPACE=$PWD
MACHINE_PROGRESS=false
PATH_RECORD_FD_PATH=../record
get_path_identity MEDIA_WORKSPACE_IDENTITY "$PWD" directory || exit 81
trap cleanup EXIT
trap 'request_shutdown TERM 143' TERM
probe_duration_microseconds() {
    printf -v "$1" '%s' 1000000
}
run_supervised_command() {
    [[ $1 == ffmpeg && ${!#} == "$HLS_REMUX_TMP" ]] || exit 82
    printf 'remux' >"$HLS_REMUX_TMP"
    ln -- "$HLS_REMUX_TMP" ../anchor
    DOWNLOAD_STATUS=0
    if [[ $mode == unverified || $mode == lookup-term ]]; then
        stat() {
            if [[ ${!#} == "$HLS_REMUX_TMP" && ! -e ../injected ]]; then
                printf '%s' "$mode" >../injected
                if [[ $mode == lookup-term ]]; then kill -TERM "$$"; fi
                return 1
            fi
            command stat "$@"
        }
    else
        printf 'owned scratch' >scratch
        if [[ $mode != published-* ]]; then
            printf 'occupied' >clip.mkv
            ln -- clip.mkv ../occupied
        fi
        if [[ $mode == collision ]]; then
            error() {
                [[ $1 == 'the final MKV appeared during publication;'* ]] || exit 85
                printf 'collision' >../injected
                kill -TERM "$BASHPID"
            }
        fi
    fi
}
mv() {
    [[ $1 == -nT && $3 == "$HLS_REMUX_TMP" && $4 == "$PWD"/.yt-dlp-retained-remux.*.mkv ]] || exit 83
    command mv "$@" || exit 84
    if [[ $mode == moved ]]; then
        printf 'moved' >../injected
        kill -TERM "$BASHPID"
    fi
}
if [[ $mode == *record-invalid || $mode == *transfer-term || $mode == ordinary-start ]]; then
    MODE=video
    OUTPUT_DIR=$PWD
    YOUTUBE_HLS_FIREFOX=true
    if [[ $mode == ordinary-* ]]; then YOUTUBE_HLS_FIREFOX=false; fi
    PRIVATE_TRANSPORT=native
    YTDLP_BIN=yt-dlp
    YT_DLP_OPTIONS=(--format 'video selection')
    DOWNLOAD_WAITED_STATUS=0 # Earlier metadata success does not belong to this transfer.
    read_native_output_template() { printf -v "$1" '%s' "$PWD/clip.mp4"; }
    run_supervised_ytdlp() {
        [[ $# == 7 && $1 == yt-dlp && $2 == --format && $3 == 'video selection' &&
           $4 == --output && $5 == "$PWD/clip.mp4" && $6 == --load-info-json &&
           $7 == "$PRIVATE_ARIA2_METADATA/transfer-plan.json" ]] || exit 85
        printf '%s' "$mode" >../injected
        if [[ $mode == ordinary-start ]]; then
            kill -TERM "$BASHPID"
            exit 86
        fi
        DOWNLOAD_WAITED_STATUS=0
        if [[ $mode == *transfer-term ]]; then
            DOWNLOAD_STATUS=125 # The caller has not copied the child's status yet.
            kill -TERM "$BASHPID"
            exit 87
        fi
        DOWNLOAD_STATUS=0
        printf '%s\0\n' "$PWD/clip.mp4" >../record
    }
    remove_owned_url_batch() { return 0; }
    execute_selected_transport
    finalize_download
    exit 90
elif [[ $mode == record-missing ]]; then
    PATH_RECORD_FD_PATH=../missing
    printf '%s' "$mode" >../injected
elif [[ $mode == source-lookup* || $mode == ordinary-term ]]; then
    stat() {
        if [[ ${!#} == "$PWD/clip.mp4" && ! -e ../injected ]]; then
            printf '%s' "$mode" >../injected || exit 98
            if [[ $mode == *-term ]]; then kill -TERM "$$" || exit 99; fi
            return 1
        fi
        command stat "$@"
    }
    if [[ $mode == ordinary-term ]]; then validate_and_publish_result; exit 90; fi
elif [[ $mode == published-* && $mode != published-late ]]; then
    ln() {
        command ln "$@" || return 1
        if [[ $1 == -LT && $4 == "$PWD/clip.mkv" ]]; then
            command mv -T -- ../substitute "$4" || exit 98
            printf '%s' "$mode" >../injected || exit 99
            if [[ $mode == published-term ]]; then kill -TERM "$BASHPID"; fi
        fi
    }
fi
if [[ $mode == alloc-* ]]; then
    neighbor=$3
    if [[ $mode == alloc-case ]]; then shopt -s nocasematch; fi
    mktemp() {
        [[ $# == 3 && $1 == "--tmpdir=$PWD" && $2 == --suffix=.mkv &&
            $3 == .yt-dlp-remux.XXXXXXXX ]] || exit 92
        printf '%s' "$mode" >../injected || exit 93
        case $mode in
            alloc-nul) printf '%s\0\n' "$neighbor" ;;
            alloc-nul-end) printf '%s\n\0' "$neighbor" ;;
            alloc-no-lf) printf '%s' "$neighbor" ;;
            alloc-two-lf) printf '%s\n\n' "$neighbor" ;;
            *) printf '%s\n' "$neighbor" ;;
        esac || exit 94
        if [[ $mode == alloc-term ]]; then kill -TERM "$$" || exit 95; fi
        if [[ $mode == alloc-error ]]; then return 17; fi
    }
    # Even chmod of an already private file would touch the wrong inode.
    chmod() { exit 96; }
    run_supervised_command() { exit 97; }
fi
if [[ $mode == source || $mode == pair ]]; then
    count=1
    if [[ $mode == pair ]]; then count=2; fi
    set -T
    trap 'if ((${#MEDIA_RETAINED_PATHS[@]} == count && ${#MEDIA_RETAINED_IDENTITIES[@]} < count)); then
              trap - DEBUG
              printf "%s" "$mode" >../injected
              kill -TERM "$BASHPID"
          fi' DEBUG
fi
remux_hls_result
if [[ $mode == published-late ]]; then
    [[ clip.mkv -ef ../anchor ]] || exit 98
    command mv -T -- ../substitute clip.mkv || exit 99
    printf '%s' "$mode" >../injected
    MODE=video
    validate_final_media_file() { exit 89; }
    validate_and_publish_result
fi
exit 91
'''
        allocations = ('alloc-short', 'alloc-parent', 'alloc-no-lf', 'alloc-nul', 'alloc-error',
                       'alloc-data', 'alloc-mode', 'alloc-link', 'alloc-symlink', 'alloc-term',
                       'alloc-seven', 'alloc-two-lf', 'alloc-case', 'alloc-nul-end')
        early = ('record-missing', 'record-invalid', 'source-lookup', 'source-lookup-term',
                 'ordinary-term', 'transfer-term', 'ordinary-record-invalid',
                 'ordinary-transfer-term', 'ordinary-start')
        published = ('published-change', 'published-term', 'published-late')
        for mode in ('source', 'moved', 'pair', 'unverified', 'lookup-term', 'collision',
                     *early, *published, *allocations):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as name, ExitStack() as held:
                root = Path(name)
                work = root / 'media'
                work.mkdir(mode=0o700)
                (root / 'definitions').write_text(engine.removesuffix('main "$@"\n'), encoding='utf-8')
                source = work / 'clip.mp4'
                source.write_bytes(b'repaired')
                original = source.lstat()
                (root / 'record').write_text(f'{source}\n', encoding='utf-8')
                neighbor = work / '.yt-dlp-remux.Abc123XY.mkv'
                if mode in published:
                    substitute = root / 'substitute'
                    substitute.write_bytes(b'other media')
                    substitute_stat = substitute.lstat()
                if mode in allocations:
                    if mode == 'alloc-short':
                        neighbor = neighbor.with_suffix('')
                    elif mode == 'alloc-seven':
                        neighbor = work / '.yt-dlp-remux.Abc123X.mkv'
                    elif mode == 'alloc-case':
                        neighbor = work / '.yt-dlp-remux.Abc123XY.MKV'
                    elif mode == 'alloc-parent':
                        neighbor = root / neighbor.name
                    payload = b'preserve' if mode in ('alloc-data', 'alloc-term') else b''
                    target = root / 'target' if mode == 'alloc-symlink' else neighbor
                    target.write_bytes(payload)
                    target.chmod(0o640 if mode == 'alloc-mode' else 0o600)
                    if mode == 'alloc-symlink':
                        neighbor.symlink_to(target)
                    elif mode == 'alloc-link':
                        os.link(target, root / 'second-name')
                    guard = held.enter_context(target.open('rb'))
                    before = os.fstat(guard.fileno())
                    entry = neighbor.lstat()
                    (work / 'scratch').write_bytes(b'preserve the workspace')
                result = subprocess.run(
                    ['bash', '-c', actor, 'actor', mode, str(HELPER), str(neighbor)], cwd=work, timeout=8,
                    stdin=subprocess.DEVNULL, capture_output=True, check=False,
                )
                self.assertEqual((root / 'injected').read_bytes(), mode.encode('ascii'), result.stderr)
                allocation_failure = mode in allocations and mode != 'alloc-term'
                refused = mode in ('unverified', 'record-missing', 'source-lookup', 'published-change')
                invalid_record = mode in ('record-invalid', 'ordinary-record-invalid')
                expected = 13 if refused or allocation_failure else 143
                if invalid_record:
                    expected = 1
                elif mode == 'published-late':
                    expected = 73
                self.assertEqual(result.returncode, expected, result.stderr)
                if invalid_record:
                    self.assertIn(b'yt-dlp did not report a valid final media path', result.stderr)
                if mode == 'published-late':
                    self.assertIn(b'the remuxed media changed before validation.', result.stderr)
                if mode == 'source-lookup':
                    self.assertIn(b'the remux source is missing or unsafe.', result.stderr)
                if mode == 'record-missing':
                    self.assertIn(b'unable to read the intermediate file path.', result.stderr)
                if mode == 'published-change':
                    self.assertIn(b'unable to confirm the final MKV identity during publication.', result.stderr)
                self.assertNotIn(b'unbound variable', result.stderr)
                self.assertNotIn(b'workspace cleanup was incomplete', result.stderr)
                if mode == 'ordinary-start':
                    self.assertFalse(os.path.lexists(work), result.stderr)
                    self.assertNotIn(b'preserving local media', result.stderr)
                    continue
                if invalid_record or mode in ('transfer-term', 'ordinary-transfer-term'):
                    self.assertIn(b'preserving local media for inspection: ' + os.fsencode(work), result.stderr)
                self.assertTrue(source.is_file(), result.stderr)
                self.assertTrue(os.path.samestat(original, source.lstat()))
                self.assertEqual(source.read_bytes(), b'repaired')
                recorded = work / 'clip.mkv' if mode == 'published-late' else source
                suffix = b'\0\n' if invalid_record else b'\n'
                self.assertEqual((root / 'record').read_bytes(), os.fsencode(recorded) + suffix)
                if mode in allocations:
                    self.assertEqual(result.stdout, b'')
                    diagnostic = b'Error: unable to create the temporary MKV file.\n'
                    self.assertEqual(result.stderr, diagnostic if allocation_failure else b'')
                    self.assertTrue(os.path.samestat(entry, neighbor.lstat()))
                    self.assertTrue(os.path.samestat(before, neighbor.stat()))
                    self.assertEqual(neighbor.stat().st_mode, before.st_mode)
                    self.assertEqual(neighbor.stat().st_nlink, before.st_nlink)
                    self.assertEqual(neighbor.read_bytes(), payload)
                    self.assertEqual((work / 'scratch').read_bytes(), b'preserve the workspace')
                    self.assertFalse(os.path.lexists(work / 'clip.mkv'))
                    continue
                if mode in early:
                    self.assertFalse(os.path.lexists(root / 'anchor'))
                    self.assertFalse(os.path.lexists(work / 'clip.mkv'))
                    continue
                if mode == 'source':
                    self.assertFalse((root / 'anchor').exists())
                    continue
                if mode in ('unverified', 'lookup-term'):
                    if mode == 'unverified':
                        self.assertIn(b'changed while FFmpeg was running', result.stderr)
                    self.assertNotIn(b'verified remuxed MKV', result.stderr)
                    self.assertFalse(os.path.lexists(work / 'clip.mkv'))
                    pattern = '.yt-dlp-remux.*.mkv'
                elif mode in published:
                    final = work / 'clip.mkv'
                    self.assertTrue(os.path.samestat(substitute_stat, final.lstat()))
                    self.assertEqual(final.read_bytes(), b'other media')
                    self.assertEqual((work / 'scratch').read_bytes(), b'owned scratch')
                    if mode == 'published-late':
                        self.assertEqual((root / 'anchor').read_bytes(), b'remux')
                        continue
                    pattern = '.yt-dlp-retained-remux.*.mkv'
                else:
                    self.assertFalse(os.path.lexists(work / 'scratch'))
                    self.assertTrue(os.path.samestat((root / 'occupied').lstat(), (work / 'clip.mkv').lstat()))
                    self.assertEqual((work / 'clip.mkv').read_bytes(), b'occupied')
                    pattern = '.yt-dlp-retained-remux.*.mkv'
                files = list(work.glob(pattern))
                self.assertEqual(len(files), 1, result.stderr)
                retained = files[0]
                self.assertTrue(os.path.samestat((root / 'anchor').lstat(), retained.lstat()))
                self.assertEqual(retained.read_bytes(), b'remux')

    def setUp(self):
        self.helper = load_plan_module('workspace_cleanup_helper')

    def test_workspace_requires_a_child_name_before_opening_the_parent(self):
        """A syntactically valid identity cannot supply a missing child name."""
        for path in ('/synthetic/work', '/synthetic/work/..', '/'):
            with self.subTest(path=path):
                argv = [str(HELPER), 'cleanup-workspace', '--path', path, '--identity', '1:2']
                stderr = io.StringIO()
                fault = OSError(errno.EIO, 'synthetic directory access')
                with (mock.patch.object(self.helper, 'directory_descriptor', side_effect=fault) as parent,
                      mock.patch.object(sys, 'argv', argv), redirect_stderr(stderr)):
                    status = self.helper.main()
                headline = stderr.getvalue().partition('\n')[0]
                if path == '/synthetic/work':
                    parent.assert_called_once_with(Path('/synthetic'), trusted_chain=True)
                    self.assertEqual(status, 70)
                    self.assertEqual(headline, 'Error: [IO_ERROR] operating-system failure '
                                               f'(errno={errno.EIO}, code=EIO)')
                else:
                    parent.assert_not_called()
                    self.assertEqual(status, 65)
                    self.assertEqual(headline, 'Error: [CLEANUP_PRESERVED] workspace must name a child directory')
                self.assertNotIn('/synthetic', stderr.getvalue())

    def test_workspace_close_preserves_the_inspection_refusal_and_cli_status(self):
        helper = self.helper

        for level in ('child', 'workspace'):
            for invalid, close_error in ((False, False), (True, False), (False, True), (True, True)):
                with (self.subTest(level=level, invalid=invalid, close_error=close_error),
                      tempfile.TemporaryDirectory() as area, ExitStack() as rescue):
                    workspace = Path(area) / 'work'
                    child = workspace / 'nested'
                    workspace.mkdir(mode=0o700)
                    child.mkdir(mode=0o700)
                    marker = child / 'owned'
                    marker.write_bytes(b'workspace evidence')
                    if invalid:
                        child.chmod(0o500)
                    root_stat = workspace.lstat()
                    child_stat = child.lstat()
                    marker_stat = marker.lstat()
                    objects = {(root_stat.st_dev, root_stat.st_ino): 'workspace',
                               (child_stat.st_dev, child_stat.st_ino): 'child'}
                    original_open, original_close = os.open, os.close
                    inspect_directory = helper.require_private_directory_descriptor
                    live, opened, closed, duplicates, released = {}, [], [], [], set()
                    refusals, injected = [], []
                    close_fault = OSError(errno.EIO, 'injected close')

                    def close_fixture_residue():
                        for fd, stage in live.items():
                            try:
                                current = os.fstat(fd)
                            except OSError as error:
                                if error.errno == errno.EBADF:
                                    continue
                                raise
                            if objects.get((current.st_dev, current.st_ino)) == stage:
                                original_close(fd)

                    rescue.callback(close_fixture_residue)

                    def opening(*args, **kwargs):
                        fd = original_open(*args, **kwargs)
                        released.discard(fd)
                        try:
                            stat_result = os.fstat(fd)
                        except BaseException as first:
                            try:
                                original_close(fd)
                            except OSError as secondary:
                                first.add_note(f'Fixture descriptor close failed (errno {secondary.errno}).')
                            raise
                        stage = objects.get((stat_result.st_dev, stat_result.st_ino))
                        if stage is not None:
                            live[fd] = stage
                            opened.append(stage)
                        return fd

                    def closing(fd):
                        if fd in released:
                            duplicates.append(fd)
                        stage = live.pop(fd, None)
                        original_close(fd)
                        if stage is None:
                            return
                        released.add(fd)
                        closed.append(stage)
                        if close_error and stage == level and not injected:
                            with self.assertRaises(OSError) as gone:
                                os.fstat(fd)
                            self.assertEqual(gone.exception.errno, errno.EBADF)
                            injected.append(stage)
                            raise close_fault

                    def inspect(fd):
                        try:
                            inspect_directory(fd)
                        except helper.PlanError as error:
                            refusals.append(error)
                            raise

                    argv = [str(HELPER), 'cleanup-workspace', '--path', str(workspace),
                            '--identity', f'{root_stat.st_dev}:{root_stat.st_ino}']
                    stderr = io.StringIO()
                    with (mock.patch.object(os, 'open', side_effect=opening),
                          mock.patch.object(os, 'close', side_effect=closing),
                          mock.patch.object(helper, 'require_private_directory_descriptor', side_effect=inspect),
                          mock.patch.object(helper, 'report_error', wraps=helper.report_error) as report,
                          mock.patch.object(sys, 'argv', argv), redirect_stderr(stderr)):
                        status = helper.main()
                    self.assertEqual(injected, [level] if close_error else [])
                    self.assertEqual(len(refusals), int(invalid))
                    self.assertEqual(duplicates, [])
                    self.assertEqual(live, {})
                    self.assertCountEqual(closed, opened)
                    self.assertTrue({'child', 'workspace'} <= set(opened))
                    preserved = invalid or (close_error and level == 'child')
                    if preserved:
                        for path, original in ((workspace, root_stat), (child, child_stat), (marker, marker_stat)):
                            current = path.lstat()
                            self.assertEqual(stat.S_IFMT(current.st_mode), stat.S_IFMT(original.st_mode),
                                             'Workspace cleanup changed the entry type')
                            self.assertTrue(os.path.samestat(current, original), 'Workspace cleanup replaced the entry')
                        self.assertEqual(marker.read_bytes(), b'workspace evidence')
                    else:
                        for path in (workspace, child, marker):
                            with self.assertRaises(FileNotFoundError) as missing:
                                path.lstat()
                            self.assertEqual(missing.exception.errno, errno.ENOENT, 'Unexpected workspace lookup error')
                    self.assertTrue(isinstance(status, int), 'Expected an integer CLI status')
                    headline = stderr.getvalue().partition('\n')[0]
                    if invalid:
                        self.assertEqual(str(refusals[0]), 'private directory must belong to the current user with mode 0700')
                        self.assertEqual(status, 65, 'the CLI must preserve the inspection refusal')
                        report.assert_called_once_with(refusals[0], 'cleanup-workspace')
                        self.assertTrue(headline.startswith('Error: [CLEANUP_PRESERVED] '),
                                        'Missing cleanup preservation diagnostic')
                        notes = getattr(refusals[0], '__notes__', [])
                        if close_error:
                            phase = 'workspace child close' if level == 'child' else 'workspace directory close'
                            self.assertEqual(notes, [f'{phase} also failed (errno {errno.EIO}).'])
                        else:
                            self.assertEqual(notes, [])
                    elif close_error:
                        self.assertEqual(status, 70)
                        report.assert_called_once_with(close_fault, 'cleanup-workspace')
                        self.assertTrue(headline.startswith('Error: [IO_ERROR] ') and
                                        headline.endswith(f' (errno={errno.EIO}, code=EIO)'),
                                        'Missing close I/O diagnostic or incorrect errno')
                    else:
                        self.assertEqual(status, 0)
                        report.assert_not_called()


class CheckpointVersionTests(unittest.TestCase):
    def test_positive_resume_authority_requires_a_known_json_integer_version(self):
        plan = load_plan_module('checkpoint_version_plan')
        token = {'provider': 'linux-file-handle', 'schema': 1, 'type': 1, 'handle': '01'}
        snapshot = {'film.webm.part': [7, 9, 1, 20, 21]}
        family_key = 'a' * 64
        state = dict(final='/fixture/media', output='/fixture/media', final_name='film.webm',
                     family='film', identity=[7, 8], incarnation=token, key=family_key,
                     transaction='b' * 64, binding='c' * 64, legacy_binding='d' * 64, owned={})
        roots = [Path('/fixture/first'), Path('/fixture/second')]
        state_path = Path('/fixture/plan')
        args = SimpleNamespace(state=str(state_path), registry=list(map(str, roots)), action='admit')
        name = plan.resource_record_name(state)
        legacy_name = family_key + '.resume.json'
        common = dict(active=False, family='film', identity=[7, 8], owned=snapshot)
        current = dict(common, incarnation=token, binding=state['binding'], version=2)
        legacy = dict(common, binding=state['legacy_binding'], version=1)

        def examine(records, outcome, *, target=name, provider=token):
            before = {path: json.dumps(value, sort_keys=True) for path, value in records.items()}
            with ExitStack() as stack:
                def patch(obj, attr, **kwargs):
                    return stack.enter_context(mock.patch.object(obj, attr, **kwargs))

                patch(plan, 'read_json', return_value=dict(state))
                patch(plan, 'resource_registry', side_effect=lambda root, _state: root)
                patch(plan, 'directory_identity', side_effect=lambda root: (7, 20 + roots.index(root)))
                patch(plan, 'directory_descriptor', side_effect=lambda path, **_kwargs: nullcontext(path))
                patch(plan, 'require_private_directory_descriptor', return_value=None)
                patch(plan.os, 'fstat', return_value=SimpleNamespace(st_dev=7, st_ino=8, st_mode=stat.S_IFDIR))
                patch(plan, 'directory_incarnation', return_value=provider)
                patch(plan.os, 'listdir', side_effect=lambda root: [p.name for p in records if p.parent == root])
                patch(plan, 'read_resource_record', side_effect=lambda path, **_kwargs: records.get(path, {}))
                patch(plan, 'resource_snapshot', return_value=snapshot)
                write = patch(plan, 'replace_private_json')
                if outcome == 'admit':
                    self.assertEqual(plan.resource_state(args), 0)
                    self.assertEqual([call.args[0] for call in write.call_args_list],
                                     [state_path, roots[0] / target, roots[1] / target])
                    self.assertEqual(write.call_args_list[0].args[1]['owned'], snapshot)
                else:
                    exc, message = {
                        'ambiguous': (plan.DestinationExistsError, 'pre-existing or ambiguous media resources'),
                        'completed': (plan.DestinationExistsError, 'final media destination already exists'),
                        'active': (plan.ResourceBusyError, 'media resources remain reserved'),
                        'changed': (plan.PlanError, 'destination incarnation could not be revalidated'),
                    }[outcome]
                    with self.assertRaisesRegex(exc, message):
                        plan.resource_state(args)
                    write.assert_not_called()
            self.assertEqual({path: json.dumps(value, sort_keys=True) for path, value in records.items()}, before)

        # A repeated registry must not duplicate writes or hide the next root.
        with self.subTest(case='repeated registry'), mock.patch.object(
                args, 'registry', [str(roots[0]), str(roots[0]), str(roots[1])]):
            examine({roots[1] / name: current}, 'admit')

        with self.subTest(case='listed checkpoint disappeared'), tempfile.TemporaryDirectory() as folder:
            registry = Path(folder)
            record = registry / name
            self.assertEqual(plan.read_resource_record(record), {})
            with (mock.patch.object(plan.os, 'listdir', return_value=[name]),
                  self.assertRaisesRegex(plan.PlanError, 'resource ownership inventory changed during admission')):
                plan.check_reservation_inventory(state, [(registry, record)], token)

        for key, model, accepted in ((legacy_name, legacy, (1, 2)), (name, current, (2,))):
            for wire in ('{}', '{"version":null}', '{"version":false}', '{"version":true}',
                         '{"version":1.0}', '{"version":2.0}', '{"version":"2"}', '{"version":3}'):
                with self.subTest(key=key, wire=wire):
                    row = {k: v for k, v in model.items() if k != 'version'}
                    examine({roots[0] / key: {**row, **json.loads(wire)}}, 'ambiguous')
            for version in accepted:
                with self.subTest(key=key, version=version):
                    examine({roots[0] / key: dict(model, version=version)}, 'admit')
        with self.subTest(version=1, shape='current incarnation'):
            examine({roots[0] / name: dict(current, version=1)}, 'ambiguous')
        # Change one field of the accepted legacy record at a time. A wrong
        # digest would mask a missing directory or family check.
        for shape, fields in (('different owner', {'identity': [7, 18]}),
                              ('current binding', {'binding': state['binding']}),
                              ('different family', {'family': 'other'})):
            with self.subTest(version=1, shape=shape):
                examine({roots[0] / legacy_name: dict(legacy, **fields)}, 'ambiguous')
        # A digest alone cannot establish that the fields beside it agree.
        for shape, fields in (('identity', {'identity': [7, 18]}),
                              ('family', {'family': 'other'}),
                              ('incarnation', {'incarnation': dict(token, handle='02')}),
                              ('schema type', {'incarnation': dict(token, schema=True)})):
            with self.subTest(version=2, shape=shape):
                examine({roots[0] / name: {**current, **fields}}, 'ambiguous')
        with self.subTest(shape='mtime before 1970'), mock.patch.dict(
                snapshot, {'film.webm.part': [7, 9, 1, -20, 21]}):
            examine({roots[0] / name: dict(current, owned=snapshot.copy())}, 'admit')
            changed = {'film.webm.part': [7, 9, 1, -19, 21]}
            examine({roots[0] / name: dict(current, owned=changed)}, 'ambiguous')
        for size in (True, 1.0):
            malformed = {'film.webm.part': [7, 9, size, 20, 21]}
            for key, model in ((legacy_name, legacy), (name, current)):
                with self.subTest(version=model['version'], size_type=type(size)):
                    examine({roots[0] / key: dict(model, owned=malformed)}, 'ambiguous')
            invalid = dict(state, owned=malformed)
            with self.assertRaisesRegex(plan.PlanError, 'invalid resource ownership inventory'):
                plan.checked_resource_location(invalid)
            with mock.patch.object(plan, 'read_json', return_value=invalid), \
                    mock.patch.object(Path, 'stat', side_effect=AssertionError('invalid evidence reached stat')), \
                    self.assertRaisesRegex(plan.PlanError, 'invalid native ownership evidence'):
                plan.owned_native_input(Path('/fixture/media/film.webm.part'), str(state_path))
        with mock.patch.dict(state):
            del state['legacy_binding']
            examine({roots[0] / legacy_name: dict(legacy, binding=None)}, 'ambiguous')
            examine({roots[0] / legacy_name: dict(legacy, version=2, binding=state['binding'])}, 'ambiguous')
            with mock.patch.dict(state, incarnation=None, binding=legacy['binding']):
                examine({roots[0] / legacy_name: legacy}, 'admit', target=legacy_name, provider=None)
        for kind, fields in (('active', {'active': True}), ('completed', {'completed': 'film.webm.part'})):
            with self.subTest(veto=kind):
                examine({roots[0] / name: current, roots[1] / name: dict(current, version=3, **fields)}, kind)
        # Either passive history can establish the match. A record without
        # a matching binding can still veto a completed name in either order.
        for matching, other in (roots, roots[::-1]):
            with self.subTest(matching=matching):
                # A conflicting identity skips the inventory-wide check,
                # but the completed name at the selected path still counts.
                different = dict(current, identity=[7, 18], binding=None)
                records = {matching / name: current, other / name: different}
                examine(records, 'admit')
                different['completed'] = 'film.webm.part'
                examine(records, 'completed')
        # A change in handle availability can leave both histories in one
        # registry. Neither name may hide a completed file in the other.
        completed = {'completed': 'film.webm.part'}
        with self.subTest(completed_record='legacy'):
            examine({roots[0] / name: current, roots[0] / legacy_name: {**legacy, **completed}}, 'completed')
        with self.subTest(completed_record='current'), mock.patch.dict(
                state, incarnation=None, binding=state['legacy_binding']):
            examine({roots[0] / legacy_name: legacy, roots[0] / name: {**current, **completed}},
                    'completed', target=legacy_name, provider=None)
        # A proven different directory generation is independent. A second
        # partial record alone still cannot override a current mismatch.
        older = dict(current, incarnation=dict(token, handle='02'), **completed)
        examine({roots[0] / name: current, roots[0] / plan.resource_record_name(dict(state, **older)): older},
                'admit')
        examine({roots[0] / name: current, roots[1] / name: older}, 'completed')
        examine({roots[0] / name: dict(current, binding=None), roots[0] / legacy_name: legacy}, 'ambiguous')
        # An active record at the very name we would replace cannot be
        # dismissed on the strength of contradictory fields inside it.
        active = dict(current, active=True, owned={}, transaction='e' * 64)
        for field, value in (('identity', [7, 18]), ('family', 'other'),
                             ('incarnation', older['incarnation'])):
            with self.subTest(active_mismatch=field):
                examine({roots[0] / name: current, roots[1] / name: {**active, field: value}}, 'active')
        # Only the inventory sees a reservation under another name.
        for family, outcome in (('film.part2', 'active'), ('film2', 'admit')):
            with self.subTest(reserved_family=family):
                other = dict(active, family=family)
                examine({roots[0] / name: current, roots[1] / 'other.resume.json': other}, outcome)
        # A new observation alone cannot prove that an active owner belongs to an older directory.
        changed = older['incarnation']
        with mock.patch.dict(state, incarnation=None, binding=legacy['binding']):
            examine({roots[0] / legacy_name: legacy, roots[1] / name: active}, 'active', provider=changed)
        # A completed name cannot mask an active owner of the next exact path.
        examine({roots[0] / name: {**current, **completed},
                 roots[1] / name: dict(active, identity=[7, 18])}, 'active')
        # A family conflict precedes revalidation. The exact-name check follows it.
        examine({roots[1] / name: dict(active, identity=[7, 18])}, 'changed', provider=changed)
        examine({roots[1] / name: active}, 'active', provider=changed)
        old_name = plan.resource_record_name(dict(state, incarnation=older['incarnation']))
        examine({roots[0] / name: current, roots[1] / old_name: dict(active, incarnation=older['incarnation'])},
                'admit')


class CoordinationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='coordination-integration-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name in ('primary', 'fallback', 'output', 'runtime', 'home'):
            (self.root / name).mkdir(mode=0o700)
        self.output = self.root / 'output'
        self.alias = self.root / 'alias'
        self.alias.symlink_to(self.output, target_is_directory=True)
        leaf = f'yt-dlp-aria2-downloader-{os.geteuid()}'
        self.registries = [self.root / name / leaf for name in ('primary', 'fallback')]
        source = (PROJECT / 'download-video.sh').read_text()
        self.assertTrue(source.endswith('main "$@"\n'))
        (self.root / 'engine-functions.sh').write_text(source[:-len('main "$@"\n')])
        (self.root / 'helper.py').write_text(HELPER_SHIM)
        (self.root / 'actor.sh').write_text(ACTOR)
        self.env = dict(os.environ, COORDINATION_FIXTURE=str(self.root), COORDINATION_HELPER=str(HELPER),
                        COORDINATION_READ_CASE='',
                        HOME=str(self.root / 'home'), XDG_RUNTIME_DIR=str(self.root / 'runtime'),
                        PYTHONDONTWRITEBYTECODE='1', YTDLP_ARIA2_SUPERVISED_SESSION='false')
        self.actors = []

    def test_invalid_utf8_keeps_the_stream_close_error_on_the_cause(self):
        plan = load_plan_module('plan_json')
        path = self.root / 'invalid.json'
        path.write_bytes(b'\xff')
        path.chmod(0o600)
        close_error = OSError(errno.EIO, 'injected stream close')
        opened = os.fdopen

        def faulty_reader(*args, **kwargs):
            stream = opened(*args, **kwargs)
            close = stream.close

            def fail_close():
                close()
                raise close_error

            stream.close = fail_close
            return stream

        with mock.patch.object(os, 'fdopen', faulty_reader), self.assertRaises(plan.PlanError) as caught:
            plan.read_json(path, 'fixture')
        error = caught.exception
        self.assertEqual((error.diagnostic_id, error.errno_number), ('PLAN_INVALID', None))
        self.assertIsInstance(error.__cause__, UnicodeDecodeError)
        self.assertEqual(error.__cause__.__notes__, ['Private JSON stream close also failed (errno 5).'])

    def test_ordinary_replay_preserves_an_escaped_surrogate(self):
        plan = self.root / 'plan.json'
        request = self.root / 'request'
        state = self.root / 'resources.json'
        request.write_bytes(b'https://example.invalid/video\n')
        request.chmod(0o600)
        selected = {'filename': str(self.output / 'film.webm'), 'protocol': 'http',
                    'url': 'https://example.invalid/stream'}
        description = 'cut emoji \ud83d'
        plan.write_bytes(json.dumps({'description': description, 'requested_downloads': [selected]}).encode())
        plan.chmod(0o600)
        info = self.output.stat()
        result = self.helper('resource-plan', '--plan', plan, '--state', state, '--url-file', request,
                             '--output-dir', self.output, '--final-output-dir', self.output, '--mode', 'video',
                             '--final-output-identity', f'{info.st_dev}:{info.st_ino}')
        self.assertEqual(result.stderr, b'')
        self.assertRegex(result.stdout, rb'^exclusive [a-f0-9]{64}\n\Z')
        replay = json.loads((self.root / 'transfer-plan.json').read_text(encoding='utf-8'))
        self.assertEqual(replay['description'], description)
        self.assertEqual(json.loads(state.read_text(encoding='utf-8'))['final_name'], 'film.mkv')

    def test_replay_creation_and_output_failure_keep_distinct_owners(self):
        prefix, entry, _ = ACTOR.partition('\nacquire_resource_reservations\n')
        self.assertTrue(entry)
        actor = prefix + r'''
printf '%s\n' "$YTDLP_BATCH_FILE_TMP"
if [[ $CASE == transfer-plan.json || $CASE == resources.json ]]; then
    mv -- "$COORDINATION_FIXTURE/neighbour" "$PRIVATE_ARIA2_METADATA/$CASE"
else
    python3() {
        if [[ $1 != -I || $2 != -B || $3 != "$PRIVATE_ARIA2_HELPER" || $4 != resource-plan || $CASE == close-* ]]; then
            command python3 "$@"
        elif [[ $CASE == output ]]; then
            command python3 "$@" >/dev/full
        elif [[ $CASE == short-receipt ]]; then
            local replay=$PRIVATE_ARIA2_METADATA/transfer-plan.json state=$PRIVATE_ARIA2_METADATA/resources.json
            mv -- "$COORDINATION_FIXTURE/neighbour" "$replay" || return 95
            printf 'unregistered' >"$state" || return 96
            printf 'owned %s %s' "$(stat -c '%d:%i' -- "$state")" "$(stat -c '%d:%i' -- "$replay")"
        else
            command python3 "$@" || return 92
            mv -- "$PRIVATE_ARIA2_METADATA/$CASE_TARGET" "$COORDINATION_FIXTURE/$CASE" || return 93
            mv -- "$COORDINATION_FIXTURE/neighbour" "$PRIVATE_ARIA2_METADATA/$CASE_TARGET" || return 94
        fi
    }
fi
acquire_resource_reservations
exit 91
'''
        for case in ('transfer-plan.json', 'resources.json', 'swap-replay', 'swap-state',
                     'short-receipt', 'close-replay', 'close-state', 'output'):
            with self.subTest(case=case):
                swapped = case.startswith('swap-')
                late = case.startswith('close-')
                target = {'state': 'resources.json', 'replay': 'transfer-plan.json',
                          'receipt': 'transfer-plan.json'}.get(case.split('-')[-1], case)
                other = self.root / ('neighbour' if not late else case)
                self.assertFalse(os.path.lexists(other))
                other.write_bytes(b'other')
                with other.open('rb') as original:
                    result = subprocess.run(
                        ['bash', '-s'], input=actor.encode(),
                        env=dict(self.env, COORDINATION_OUTPUT=str(self.output),
                                 COORDINATION_NAME='test.mp4', CASE=case, CASE_TARGET=target,
                                 COORDINATION_LATE_CLOSE=target if late else ''),
                        capture_output=True, timeout=12)
                    line, = result.stdout.splitlines()
                    batch = Path(os.fsdecode(line))
                    self.assertTrue(batch.name.startswith('.url-batch.'))
                    self.assertFalse(os.path.lexists(batch))
                    self.assertTrue(batch.parent.is_relative_to(self.root))
                    for registry in self.registries:
                        self.assertEqual([p for p in registry.iterdir() if p.name.startswith('resource-')], [])
                    if late:
                        self.assertEqual(result.returncode, 70, result.stderr)
                        self.assertEqual(result.stderr.count(b'INJECTED_PIN_CLOSE'), 1)
                        self.assertIn(b'code=EIO', result.stderr)
                        if case == 'close-state':
                            self.assertFalse(os.path.lexists(batch.parent / 'resources.json'))
                        for name in ('transfer-plan.json', 'cookies.txt', 'plan.json'):
                            self.assertFalse(os.path.lexists(batch.parent / name), name)
                    elif case != 'output':
                        neighbour = batch.parent / target
                        if swapped:
                            self.assertTrue((self.root / case).is_file())
                            self.assertEqual(result.returncode, 73, result.stderr)
                            self.assertIn(b'unable to authenticate the private transfer', result.stderr)
                        elif case == 'short-receipt':
                            self.assertEqual(result.returncode, 65, result.stderr)
                            message = b'Error: unable to acquire the media resource reservation safely.'
                            self.assertEqual(result.stderr.splitlines().count(message), 1, result.stderr)
                            self.assertTrue((batch.parent / 'resources.json').is_file(), result.stderr)
                            self.assertEqual((batch.parent / 'resources.json').read_bytes(), b'unregistered')
                        else:
                            self.assertEqual(result.returncode, 65, result.stderr)
                            self.assertIn(b'[PRIVATE_STORAGE]', result.stderr)
                            self.assertIn(b'code=EEXIST', result.stderr)
                        self.assertTrue(neighbour.is_file(), result.stderr)
                        self.assertTrue(os.path.samestat(neighbour.lstat(), os.fstat(original.fileno())))
                        self.assertEqual(neighbour.read_bytes(), b'other')
                        self.assertIn(b'preserving ambiguous private aria2', result.stderr)
                        for name in ('plan.json', 'cookies.txt', 'aria2.input', 'manifest.json',
                                     'transfer-plan.json', 'resources.json'):
                            if name != target and not ((swapped or case == 'short-receipt') and name == 'resources.json'):
                                self.assertFalse(os.path.lexists(batch.parent / name), name)
                    else:
                        self.assertEqual(result.returncode, 70, result.stderr)
                        self.assertEqual(result.stderr.count(b'INJECTED_RESERVATION_OUTPUT'), 1)
                        self.assertIn(b'code=ENOSPC', result.stderr)
                        self.assertFalse(os.path.lexists(batch.parent))

    def test_cleanup_distinguishes_absence_from_failed_lookup(self):
        actor = r'''
source "$COORDINATION_FIXTURE/engine-functions.sh"
PRIVATE_ARIA2_METADATA=$1
get_path_identity PRIVATE_ARIA2_METADATA_IDENTITY "$1" directory || exit 80
status=0
remove_recorded_private_aria2_sensitive_file "$2" "$3" || status=$?
printf 'recorded=%s\n' "$status"
status=0
remove_active_private_aria2_sensitive_metadata || status=$?
printf 'unregistered=%s\n' "$status"
PATH_RECORD_IDENTITY=$3
status=0
remove_owned_path_record_temp "$2" || status=$?
printf 'record=%s\n' "$status"
HLS_REMUX_TMP=$2
HLS_REMUX_TMP_IDENTITY=$3
exec {HLS_REMUX_FD}<&"$5" || exit 81
opened_fd=$HLS_REMUX_FD
opened_path="/proc/${BASHPID}/fd/${opened_fd}"
HLS_REMUX_FD_PATH=$opened_path
[[ $opened_path -ef /proc/${BASHPID}/fd/$5 ]] || exit 82
status=0
remove_owned_hls_remux_temp || status=$?
printf 'remux=%s safe=%s\n' "$status" "$MEDIA_WORKSPACE_CLEANUP_SAFE"
if [[ $status == 1 ]]; then
    [[ $HLS_REMUX_TMP == "$2" && $HLS_REMUX_TMP_IDENTITY == "$3" &&
        $HLS_REMUX_FD == "$opened_fd" && $HLS_REMUX_FD_PATH == "$opened_path" &&
        $opened_path -ef /proc/${BASHPID}/fd/$5 ]] || exit 83
    close_hls_remux_fd
else
    [[ -z $HLS_REMUX_TMP && -z $HLS_REMUX_TMP_IDENTITY ]] || exit 84
fi
[[ -z $HLS_REMUX_FD && -z $HLS_REMUX_FD_PATH ]] || exit 85
# A shell redirection could itself reuse the descriptor under test.
python3 -I -S -B -c '
import os, sys
os.stat(sys.argv[2])
try:
    os.lstat(sys.argv[1])
except FileNotFoundError:
    pass
else:
    raise SystemExit(86)
' "$opened_path" "/proc/$BASHPID/fd/$5" || exit $?
if [[ $4 == last ]]; then
    OUTPUT_LOCK_ROOT=${1%/*}
    status=0
    remove_marked_private_aria2_sensitive_metadata "$1" plan.json || status=$?
    printf 'marked=%s\n' "$status"
    python3() { printf 'injected\n' >&2; return 0; }
    status=0
    remove_marked_private_aria2_sensitive_metadata "$1" plan.json || status=$?
    printf 'empty=%s\n' "$status"
fi
'''
        directory = self.root / '.yt-dlp-aria2.a1234567'
        directory.mkdir(mode=0o700)
        marker = directory / '.yt-dlp-aria2-owner-v1'
        marker.write_bytes(b'yt-dlp-aria2-private-staging-v1\n')
        marker.chmod(0o600)
        path = directory / 'aria2.input'
        path.write_bytes(b'other')
        with path.open('rb') as original:
            stamp = os.fstat(original.fileno())
            identity = f'{stamp.st_dev}:{stamp.st_ino}'

            def observe(target, expected, lookup_errno, phase='normal'):
                with self.assertRaises(OSError) as exc:
                    target.lstat()
                self.assertEqual(exc.exception.errno, lookup_errno)
                descriptor = original.fileno()
                result = subprocess.run(
                    ['bash', '-s', '--', directory, target, identity, phase, str(descriptor)],
                    pass_fds=(descriptor,), input=actor.encode(), env=self.env, capture_output=True, timeout=8,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, expected)
                if phase == 'last':
                    self.assertEqual(result.stderr, b'injected\n')

            refused = b'recorded=1\nunregistered=1\nrecord=1\nremux=1 safe=false\n'
            absent = b'record=0\nremux=0 safe=true\n'
            with self.subTest(case='not-directory'):
                observe(path / 'leaf', refused, errno.ENOTDIR)
            if os.geteuid() != 0:
                directory.chmod(0o600)
                try:
                    with self.subTest(case='denied'):
                        observe(path, refused, errno.EACCES)
                finally:
                    directory.chmod(0o700)
            self.assertTrue(os.path.samestat(path.lstat(), stamp))
            self.assertEqual(path.read_bytes(), b'other')
            path.unlink()
            observe(path, b'recorded=0\nunregistered=0\n' + absent, errno.ENOENT)
            last = directory / 'resources.json'
            last.symlink_to('absent')
            observe(path, b'recorded=0\nunregistered=1\n' + absent + b'marked=0\nempty=1\n', errno.ENOENT, 'last')
            self.assertEqual(os.readlink(last), 'absent')

    def test_input_cleanup_preserves_transfer_status(self):
        commit_failure = b'unable to confirm publication of the aria2 transfer.'
        actor = r'''
source "$COORDINATION_FIXTURE/engine-functions.sh"
PRIVATE_ARIA2_HELPER="$COORDINATION_FIXTURE/helper.py"
OUTPUT_DIR=$PWD/output
OUTPUT_LOCK_ROOT=$PWD/runtime
RESULT_FILE=''
URL=https://example.invalid/synthetic
trap cleanup EXIT
prepare_private_work_files
PRIVATE_TRANSPORT=direct
MODE=audio
MACHINE_PROGRESS=false
ARIA2_DIRECT_OPTIONS=()
if [[ $PHASE == replay-* ]]; then
    trap 'request_shutdown TERM 143' TERM
    MEDIA_WORKSPACE=$OUTPUT_DIR
    get_path_identity MEDIA_WORKSPACE_IDENTITY "$OUTPUT_DIR" directory || exit 80
fi
printf '%s\n' "$FIXTURE_PLAN" >"$PRIVATE_ARIA2_PLAN"
exec 3>&1
replace() {
    mv -T -- "$PWD/neighbour" "$PRIVATE_ARIA2_METADATA/$TARGET" || exit 81
    printf '%s\n' "$PRIVATE_ARIA2_METADATA/$TARGET" >&3
}
python3() {
    if [[ $1 == -I && $2 == -B && $3 == "$PRIVATE_ARIA2_HELPER" && $4 == commit && $PHASE == commit-output ]]; then
        command python3 "$@" >/dev/full
    elif [[ $1 == -I && $2 == -B && $3 == "$PRIVATE_ARIA2_HELPER" && $4 == build ]]; then
        if [[ $PHASE == collision ]]; then replace; fi
        if [[ $PHASE == short ]]; then
            receipt=$(command python3 "$@") || exit 82
            [[ $receipt == *$'\n.' ]] || exit 84
            printf '%s\n' "$PRIVATE_ARIA2_INPUT" >&3
            printf '%s' "${receipt%.}"
            return
        fi
        if [[ $PHASE == output ]]; then
            printf '%s\n' "$PRIVATE_ARIA2_INPUT" >&3
            command python3 "$@" >/dev/full || return $?
            exit 86
        fi
        command python3 "$@" || return $?
        if [[ $PHASE == registration* ]]; then replace; fi
    else
        command python3 "$@"
    fi
}
run_supervised_command() {
    [[ $1 == bash && $5 == aria2c &&
       $6 == "--input-file=$PRIVATE_ARIA2_INPUT" ]] || exit 83
    if [[ $PHASE == commit* || $PHASE == replay-* ]]; then
        printf 'component' >"$PRIVATE_ARIA2_STAGING/item-000.download" || exit 87
        printf '%s\n' "$PRIVATE_ARIA2_METADATA" >&3
        DOWNLOAD_STATUS=0
        DOWNLOAD_WAITED_STATUS=0
        return
    fi
    [[ $PHASE == transfer ]] || exit 83
    replace
    DOWNLOAD_STATUS=$TRANSFER
}
YTDLP_BIN=fixture
YT_DLP_OPTIONS=()
run_supervised_ytdlp() {
    [[ $PHASE == replay-* && $# == 3 && $1 == fixture && $2 == --load-info-json &&
       $3 == "$PRIVATE_ARIA2_METADATA/transfer-plan.json" && -f $OUTPUT_DIR/audio.m4a ]] || exit 88
    if [[ $PHASE == replay-done ]]; then
        printf 'final' >"$OUTPUT_DIR/audio.m4a" || exit 89
        DOWNLOAD_WAITED_STATUS=0
        DOWNLOAD_STATUS=125 # Distinguish the reaped worker from its caller.
    fi
    printf '%s\n' "$PHASE" >&2
    kill -TERM "$BASHPID"
    exit 90
}
execute_selected_transport
finalize_download
exit 85
'''
        cases = [('transfer', 'aria2.input', status) for status in (0, 29, 143)]
        cases.extend((phase, 'audio.m4a', 143) for phase in ('replay-start', 'replay-done'))
        cases.append(('commit-output', 'audio.m4a', 0))
        cases.extend(('commit', 'manifest.json', int(sig)) for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM))
        cases.extend((phase, 'aria2.input', 0) for phase in ('short', 'output'))
        cases.extend((phase, name, 0) for phase in ('collision', 'registration', 'registration-private')
                     for name in ('aria2.input', 'manifest.json'))
        for phase, name, status in cases:
            with self.subTest(phase=phase, name=name, status=status), \
                    tempfile.TemporaryDirectory(dir=self.root) as work:
                root = Path(work)
                for directory in ('output', 'runtime'):
                    (root / directory).mkdir(mode=0o700)
                plan = {'requested_downloads': [{'filename': str(root / 'output/audio.m4a'),
                                                  'url': 'http://example.invalid/audio',
                                                  'protocol': 'http'}]}
                neighbour = root / 'neighbour'
                neighbour.write_bytes(b'other')
                mode = 0o640 if phase == 'registration' else 0o600
                neighbour.chmod(mode)
                with neighbour.open('rb') as original:
                    env = dict(self.env, TRANSFER=str(status), PHASE=phase, TARGET=name,
                               COORDINATION_COMMIT_SIGNAL=str(status) if phase == 'commit' else '',
                               FIXTURE_PLAN=json.dumps(plan))
                    result = subprocess.run(['bash', '-s'], input=actor.encode(), cwd=root,
                                            env=env, capture_output=True, timeout=12)
                    self.assertEqual(len(result.stdout.splitlines()), 1, result.stderr)
                    path = Path(os.fsdecode(result.stdout.splitlines()[0]))
                    if phase.startswith('replay-'):
                        self.assertEqual(result.returncode, status, result.stderr)
                        self.assertIn(phase.encode(), result.stderr.splitlines())
                        self.assertEqual(path.parent, root / 'runtime')
                        self.assertFalse(os.path.lexists(path))
                        if phase == 'replay-done':
                            self.assertIn(b'preserving local media for inspection: ' + os.fsencode(root / 'output'),
                                          result.stderr)
                            self.assertEqual((root / 'output' / name).read_bytes(), b'final')
                        else:
                            self.assertNotIn(b'preserving local media', result.stderr)
                            self.assertFalse(os.path.lexists(root / 'output'), result.stderr)
                        continue
                    if phase == 'commit-output':
                        self.assertEqual(result.returncode, 65, result.stderr)
                        self.assertIn(b'components already published, result delivery failed', result.stderr)
                        self.assertEqual(result.stderr.count(commit_failure), 1)
                        self.assertFalse(os.path.lexists(path))
                        self.assertEqual((root / 'output' / name).read_bytes(), b'component')
                        continue
                    if phase == 'commit':
                        self.assertEqual(path.parent, root / 'runtime')
                        self.assertEqual(result.stderr.count(f'HELPER_SIGNAL={status}\n'.encode()), 1)
                        self.assertIn(b'PUB_INTERRUPTED', result.stderr)
                        self.assertFalse(os.path.lexists(path))
                        self.assertEqual(list((root / 'output').iterdir()), [])
                        self.assertEqual(result.returncode, 128 + status, result.stderr)
                        self.assertNotIn(commit_failure, result.stderr)
                        continue
                    self.assertEqual(path.parent.parent, root / 'runtime')
                    self.assertEqual(path.name, name)
                    if phase in ('short', 'output'):
                        self.assertEqual(result.returncode, 65, result.stderr)
                        if phase == 'short':
                            self.assertIn(b'invalid ownership receipt', result.stderr)
                            self.assertEqual({p.name for p in path.parent.iterdir()},
                                             {'aria2.input', 'manifest.json', '.yt-dlp-aria2-owner-v1'})
                        else:
                            self.assertIn(b'code=ENOSPC', result.stderr)
                            self.assertFalse(os.path.lexists(path.parent))
                        continue
                    self.assertTrue(os.path.lexists(path), result.stderr)
                    surviving = path.lstat()
                    self.assertTrue(os.path.samestat(surviving, os.fstat(original.fileno())))
                    self.assertEqual(stat.S_IMODE(surviving.st_mode), mode)
                    self.assertEqual(path.read_bytes(), b'other')
                    marker = path.parent / '.yt-dlp-aria2-owner-v1'
                    self.assertEqual(marker.read_bytes(), b'yt-dlp-aria2-private-staging-v1\n')
                    self.assertEqual(set(path.parent.iterdir()), {path, marker})
                    if phase == 'transfer':
                        self.assertIn(b'unable to remove the private aria2 input file.', result.stderr)
                        self.assertEqual(result.returncode, status or 13)
                        if status:
                            self.assertIn(f'Download failed with exit code {status}.'.encode(), result.stderr)
                    elif phase == 'collision':
                        self.assertIn(b'unable to build the private aria2 transfer plan.', result.stderr)
                        self.assertEqual(result.returncode, 65)
                    else:
                        self.assertIn(b'unable to authenticate the private aria2 transfer files.', result.stderr)
                        self.assertEqual(result.returncode, 13)

    def test_attestation_requires_clean_eof(self):
        """Five valid lines cannot override a terminal read error."""
        actor = r'''
source "$COORDINATION_FIXTURE/engine-functions.sh"
YTDLP_BIN=original DENO_BIN=original
mode=$1
exec 3>&1
read() {
    local code=0
    builtin read "$@" || code=$?
    if [[ $mode == fault && $code == 1 && /dev/stdin -ef "$PWD/receipt" ]]; then
        printf 'attestation read 74\n' >&3 || exit 81
        return 74
    fi
    return "$code"
}
if parse_managed_runtime_attestation "$PWD/receipt"; then
    [[ $MANAGED_RUNTIME_ATTESTED == true && $MANAGED_YTDLP_VERSION == 2026.06.09 &&
        $MANAGED_DENO_VERSION == 2.3.0 && $YTDLP_BIN == /runtime/yt-dlp/2026.06.09/yt-dlp_linux &&
        $DENO_BIN == /runtime/deno/2.3.0/deno ]] || exit 82
    printf 'accepted\n'
else
    status=$?
    [[ $MANAGED_RUNTIME_ATTESTED == false && -z $MANAGED_YTDLP_VERSION && -z $MANAGED_DENO_VERSION &&
        $YTDLP_BIN == original && $DENO_BIN == original ]] || exit 83
    exit "$status"
fi
'''
        receipt = self.root / 'receipt'
        payload = (b'runtime-contract=1\nyt-dlp-path=/runtime/yt-dlp/2026.06.09/yt-dlp_linux\n'
                   b'yt-dlp-version=2026.06.09\ndeno-path=/runtime/deno/2.3.0/deno\ndeno-version=2.3.0\n')
        receipt.write_bytes(payload)
        for mode, status, output, error in (
            ('valid', 0, b'accepted\n', b''),
            ('fault', 1, b'attestation read 74\n',
             b'Error: the managed runtime attestation is malformed or unsupported.\n'),
        ):
            with self.subTest(mode=mode):
                result = subprocess.run(['bash', '-s', '--', mode], input=actor.encode(), cwd=self.root,
                                        env=self.env, capture_output=True, timeout=5)
                self.assertEqual(result.stdout.count(b'attestation read 74\n'), int(mode == 'fault'))
                self.assertEqual((result.returncode, result.stdout, result.stderr), (status, output, error))
                self.assertEqual(receipt.read_bytes(), payload)

    def test_batch_cleanup_requires_an_owned_file(self):
        actor = r'''
source "$COORDINATION_FIXTURE/engine-functions.sh"
PRIVATE_ARIA2_HELPER="$COORDINATION_FIXTURE/helper.py"
OUTPUT_DIR=$PWD/output
OUTPUT_LOCK_ROOT=$PWD/runtime
RESULT_FILE=''
URL=https://example.invalid/synthetic
exec 3>&1
mktemp() {
    if [[ $CASE == failed && ${!#} == '.url-batch.XXXXXXXX' ]]; then
        printf 'failed\n' >&3 || exit 81
        printf '%s\n' "$PWD/neighbour"
        return 28
    fi
    command mktemp "$@"
}
trap cleanup EXIT
prepare_private_work_files
[[ $CASE != failed ]] || exit 82
[[ $(<"$YTDLP_BATCH_FILE_TMP") == https://example.invalid/synthetic ]] || exit 83
PRIVATE_TRANSPORT=native
YOUTUBE_HLS_FIREFOX=true
YT_DLP_OPTIONS=()
YTDLP_BIN=fixture
MODE=video
FINAL_OUTPUT_DIR=$OUTPUT_DIR
get_path_identity FINAL_OUTPUT_IDENTITY "$OUTPUT_DIR" directory
RESOURCE_LOCK_ROOT=$PWD/registry
RESOURCE_LOCK_ROOTS=("$RESOURCE_LOCK_ROOT")
template_phase=first
python3() {
    if [[ $1 != -I || $2 != -B || ($3 != tracks-fixture && $3 != "$PRIVATE_ARIA2_HELPER") ]]; then
        command python3 "$@"
        return
    fi
    shift 2
    if [[ $1 == tracks-fixture ]]; then
        case $2 in
            verified-summary)
                [[ $# == 8 && $3 == --plan && $4 == "$PRIVATE_ARIA2_METADATA/arte-plan.json" &&
                    $5 == --expectation && $6 == "$PRIVATE_ARIA2_METADATA/arte-expected.json" &&
                    $7 == --options && $8 == "$PRIVATE_ARIA2_METADATA/arte-options.json" ]] || exit 85
                printf '%s\0' --format video+audio --audio-multistreams --no-write-auto-subs --no-write-subs
                if [[ $CASE == arte-truncated ]]; then
                    printf '%s' --no-embed-subs
                    printf 'missing-nul\n' >&3
                elif [[ $CASE == arte-extra-empty ]]; then
                    printf '%s\0' --no-embed-subs ''
                    printf 'empty seventh field\n' >&3
                else
                    printf '%s\0' --no-embed-subs
                fi
                ;;
            *) exit 85 ;;
        esac
        return
    fi
    if [[ $2 == resource-plan ]]; then
        if [[ $CASE == arte-* ]]; then
            [[ $3 == --plan && $4 == "$PRIVATE_ARIA2_METADATA/arte-plan.json" ]] || return 90
        fi
        [[ ${!#} == --with-identities ]] || return 93
        local state="$PRIVATE_ARIA2_METADATA/resources.json" replay="$PRIVATE_ARIA2_METADATA/transfer-plan.json"
        printf 'synthetic state\n' >"$state" || return $?
        printf 'synthetic replay\n' >"$replay" || return $?
        printf 'owned %s %s\nexclusive %064d\n.' "$(stat -c '%d:%i' -- "$state")" \
            "$(stat -c '%d:%i' -- "$replay")" 0
        return
    fi
    if [[ $2 == resource-state ]]; then
        return 0
    fi
    if [[ $2 == check-native-final ]]; then
        if [[ $CASE != arte-* ]]; then
            [[ $# == 15 && ${13} == --ownership && ${14} == "$RESOURCE_STATE_FILE" && ${15} == --hls ]] || return 94
        fi
        if [[ $TEMPLATE_CASE == "$template_phase"-* ]]; then
            printf '%s\n' "$TEMPLATE_CASE" >>"$PWD/template-receipt" || return 91
            case $TEMPLATE_CASE in
                first-relative) printf 'local.ts\n' ;;
                first-truncated) printf '%s' "$OUTPUT_DIR/media.ts" ;;
                first-nul-interrupted) printf '%s\0.ts\n' "$OUTPUT_DIR/media" || return 92; return 143 ;;
                last-empty) return 0 ;;
                last-split) printf '%s\nother\n' "$OUTPUT_DIR/media.ts" ;;
                last-nul) printf '%s\0.ts\n' "$OUTPUT_DIR/media" ;;
                last-nul-failure) printf '%s\0.ts\n' "$OUTPUT_DIR/media"; return 70 ;;
                last-failure) return 70 ;;
                *) return 92 ;;
            esac
            return
        fi
        printf '%s\n' "$OUTPUT_DIR/media.ts"
        return 0
    fi
    command python3 -I -B "$@"
}
if [[ $CASE == arte-* ]]; then
    PROCESS_SUPERVISOR=supervisor-fixture
    ARTE_TRACKS_HELPER=tracks-fixture
    printf 'source plan\n' >"$PRIVATE_ARIA2_PLAN"
    run_supervised_command() {
        [[ $1 == python3 && $2 == -I && $3 == -B && $4 == supervisor-fixture &&
           $9 == -- && ${10} == python3 && ${11} == -I && ${12} == -B ]] || exit 86
        shift 12
        [[ $1 == tracks-fixture && $3 == --plan && $4 == "$PRIVATE_ARIA2_METADATA/plan.json" ]] || exit 86
        case $2 in
            catalogue) ;;
            apply)
                [[ $9 == --output && ${10} == "$PRIVATE_ARIA2_METADATA/arte-plan.json" ]] || exit 87
                if [[ $CASE == arte-refused ]]; then
                    mv -- "$PWD/neighbour" "${10}"
                    printf '%s\nrefused\n' "$YTDLP_BATCH_FILE_TMP" >&3
                    DOWNLOAD_STATUS=65
                    return
                fi
                printf 'selected plan\n' >"${10}"
                ;;
            *) exit 88 ;;
        esac
        DOWNLOAD_STATUS=0
    }
    if [[ $CASE == arte-read ]]; then
        read() {
            local code=0
            builtin read "$@" || code=$?
            if [[ $code == 1 && /dev/stdin -ef "$PRIVATE_ARIA2_METADATA/arte-arguments" ]]; then
                [[ -z $argument && ${#arte_options[@]} == 6 ]] || exit 95
                printf 'options read 74\n' >&3 || exit 96
                return 74
            fi
            return "$code"
        }
    fi
    prepare_arte_selection >&2
    [[ $CASE != arte-read && $CASE != arte-extra-empty ]] || exit 97
    [[ $PRIVATE_ARIA2_PLAN == "$PRIVATE_ARIA2_METADATA/arte-plan.json" &&
        $(<"$PRIVATE_ARIA2_PLAN") == 'selected plan' ]] || exit 89
fi
acquire_resource_reservations
template_phase=last
[[ -s $PRIVATE_ARIA2_METADATA/transfer-plan.json ]] || exit 84
if [[ $CASE == replay || $CASE == arte-* ]]; then
    mv -- "$PRIVATE_ARIA2_METADATA/$REPLACE" "$PWD/replay"
    mv -- "$PWD/neighbour" "$PRIVATE_ARIA2_METADATA/$REPLACE"
elif [[ $CASE != normal && $CASE != cancel-owned ]]; then
    mv -- "$YTDLP_BATCH_FILE_TMP" "$PWD/original"
    mv -- "$PWD/neighbour" "$YTDLP_BATCH_FILE_TMP"
fi
printf '%s\n' "$YTDLP_BATCH_FILE_TMP"
[[ $CASE != cleanup && $CASE != replay && $CASE != arte-* ]] || exit 42
inject_second_signal() {
    if [[ $BASH_COMMAND == remove_owned_url_batch && $SIGNAL_REGISTRATION_ACTIVE == true ]]; then
        trap - DEBUG
        if [[ $CASE == deferred ]]; then
            request_shutdown INT 130
        fi
        request_shutdown TERM 143
        printf 'TERM during removal %s %s\n' "$REGISTRATION_ESCALATION_REQUESTED" "${DEFERRED_SIGNAL_STATUS:-none}"
    fi
}
run_supervised_ytdlp() {
    printf 'returned\n'
    if [[ $CASE == normal ]]; then
        [[ $# == 7 && $2 == --output && $3 == "$OUTPUT_DIR/media.ts" &&
            $4 == --output && $5 == "$3" && $6 == --load-info-json &&
            $7 == "$PRIVATE_ARIA2_METADATA/transfer-plan.json" ]] || exit 93
    fi
    if [[ $CASE == deferred ]]; then
        DOWNLOAD_STATUS=0
        set -T
        trap inject_second_signal DEBUG
    elif [[ $CASE == cancel-* ]]; then
        signal_download_worker() { printf 'worker %s\n' "$1"; }
        DOWNLOAD_WORKER_PID=$BASHPID
        request_shutdown HUP 129
        DOWNLOAD_WORKER_PID=''
        DOWNLOAD_STATUS=$REQUESTED_EXIT_STATUS
        set -T
        trap inject_second_signal DEBUG
    else
        DOWNLOAD_STATUS=$TRANSFER
    fi
}
execute_selected_transport
if ((DOWNLOAD_STATUS != 0)); then finalize_download; fi
'''
        replacements = {
            'replay': ('transfer-plan.json', b'synthetic replay\n'),
            'arte-replay': ('transfer-plan.json', b'synthetic replay\n'),
            'arte-source': ('plan.json', b'source plan\n'),
            'arte-selected': ('arte-plan.json', b'selected plan\n'),
            'arte-refused': ('arte-plan.json', None),
        }
        invalid_options = {
            'arte-truncated': b'missing-nul',
            'arte-read': b'options read 74',
            'arte-extra-empty': b'empty seventh field',
        }
        invalid_templates = {
            'first-relative': 65, 'first-truncated': 65, 'first-nul-interrupted': 143,
            'last-empty': 65, 'last-split': 65, 'last-nul': 65,
            'last-failure': 70, 'last-nul-failure': 70,
        }
        for case in ('failed', 'cleanup', 'normal', 'replaced', 'transfer', 'cancel', 'deferred', *replacements,
                     'cancel-owned', 'cancel-replaced', *invalid_options, *invalid_templates):
            replace, payload = replacements.get(case, ('', b''))
            transfer = {'transfer': 23, 'cancel': 143}.get(case, 0)
            interrupted = case.startswith('cancel-')
            owned = case in ('normal', 'cancel-owned')
            with self.subTest(case=case), tempfile.TemporaryDirectory(dir=self.root) as work:
                root = Path(work)
                for name in ('output', 'runtime', 'registry'):
                    (root / name).mkdir(mode=0o700)
                neighbour = root / 'neighbour'
                neighbour.write_bytes(b'other')
                with neighbour.open('rb') as original:
                    invalid = case in invalid_templates
                    env = dict(self.env, CASE='normal' if invalid else case, TRANSFER=str(transfer),
                               REPLACE=replace, TEMPLATE_CASE=case if invalid else '')
                    result = subprocess.run(['bash', '-s'], input=actor.encode(), cwd=root, env=env,
                                            capture_output=True, timeout=10)
                    lines = result.stdout.splitlines()
                    self.assertEqual(lines.count(b'options read 74'), int(case == 'arte-read'))
                    if case in invalid_options:
                        self.assertEqual((result.returncode, lines), (65, [invalid_options[case]]))
                        self.assertEqual(result.stderr.splitlines().count(b'Error: invalid transfer options.'), 1)
                    elif invalid:
                        self.assertEqual((root / 'template-receipt').read_bytes(), (case + '\n').encode())
                        self.assertEqual(result.returncode, invalid_templates[case])
                        if case == 'first-nul-interrupted':
                            self.assertEqual(result.stderr, b'')
                        self.assertEqual(len(lines), int(case.startswith('last-')))
                        if lines:
                            self.assertEqual(Path(os.fsdecode(lines[0])).parent.parent, root / 'runtime')
                    elif case == 'failed':
                        self.assertEqual(lines, [b'failed'])
                        self.assertEqual(result.returncode, 13)
                        self.assertIn(b'unable to create the private yt-dlp URL batch file.', result.stderr)
                    else:
                        self.assertTrue(lines, (case, result.returncode, result.stderr))
                        batch = Path(os.fsdecode(lines[0]))
                        self.assertEqual(batch.parent.parent, root / 'runtime')
                        self.assertTrue(batch.name.startswith('.url-batch.'))
                        if case == 'arte-refused':
                            self.assertEqual(lines[1:], [b'refused'])
                            self.assertEqual(result.returncode, 65)
                            self.assertIn(b'track selection could not be verified', result.stderr)
                        elif case == 'deferred':
                            self.assertEqual(lines[1:], [b'returned', b'TERM during removal true 130'])
                            self.assertEqual(result.stderr.splitlines().count(
                                b'Error: unable to remove the private yt-dlp URL batch file.'), 1)
                        elif interrupted:
                            self.assertEqual(lines[1:3], [b'returned', b'worker HUP'])
                            self.assertEqual(result.returncode, 129)
                            self.assertEqual(lines[3:], [b'TERM during removal true none'])
                            self.assertIn(b'Download failed with exit code 129.', result.stderr)
                        else:
                            self.assertEqual(lines[1:], [] if case == 'cleanup' or replace else [b'returned'])
                        if owned:
                            if not interrupted:
                                self.assertEqual((result.returncode, result.stderr), (0, b''))
                            self.assertFalse(os.path.lexists(batch))
                        elif replace:
                            neighbour = batch.parent / replace
                            self.assertFalse(os.path.lexists(batch))
                            if payload is not None:
                                self.assertEqual((root / 'replay').read_bytes(), payload)
                        else:
                            neighbour = batch
                            self.assertEqual((root / 'original').read_bytes(), b'https://example.invalid/synthetic\n')
                    self.assertTrue(neighbour.is_file(), (case, result.returncode, result.stderr))
                    self.assertTrue(os.path.samestat(os.fstat(original.fileno()), neighbour.lstat()))
                    self.assertEqual(neighbour.read_bytes(), b'other')
                    if case != 'failed' and not owned and not invalid:
                        for name in ('plan.json', 'arte-plan.json', 'cookies.txt', 'transfer-plan.json'):
                            if name == replace:
                                continue
                            self.assertFalse(os.path.lexists(neighbour.parent / name), name)
                    before_reservation = case in ('failed', 'arte-refused') or case in invalid_options
                    expected_locks = [] if before_reservation else ['resource-' + '0' * 64 + '.lock']
                    self.assertEqual([p.name for p in (root / 'registry').iterdir()], expected_locks)
                    if case == 'failed' or case in invalid_options or owned or invalid:
                        self.assertEqual(list((root / 'runtime').iterdir()), [])
                    elif case == 'cleanup' or replace:
                        self.assertEqual(result.returncode, 65 if case == 'arte-refused' else 42)
                        self.assertIn(b'preserving', result.stderr)
                    else:
                        expected = 130 if case == 'deferred' else 129 if interrupted else transfer or 13
                        self.assertEqual(result.returncode, expected)
                        if transfer:
                            self.assertIn(f'Download failed with exit code {transfer}.'.encode(), result.stderr)
                        self.assertIn(b'unable to remove the private yt-dlp URL batch file.', result.stderr)

    def test_result_file_checks_the_resolved_parent_before_allocation(self):
        actor = r'''
source "$COORDINATION_FIXTURE/engine-functions.sh"
PRIVATE_ARIA2_HELPER="$COORDINATION_FIXTURE/helper.py"
OUTPUT_DIR=$PWD/output
OUTPUT_LOCK_ROOT=$PWD/runtime
RESULT_FILE=$PWD/alias/receipt
if [[ $RECEIPT_MODE == internal ]]; then RESULT_FILE=''; fi
URL=https://example.invalid/synthetic
exec 3>&1
stat() {
    if [[ $# == 4 && $1 == -c && $2 == '%d:%i' && $3 == -- && $4 == "$RESULT_FILE_PARENT" ]]; then
        printf 'probe %s\n' "$LC_ALL" >&3 || return 81
    elif [[ $# == 4 && $1 == -Lc && $2 == '%d:%i' && $3 == -- && $4 == "$PATH_RECORD_FD_PATH" ]]; then
        printf 'descriptor %s\n' "$LC_ALL" >&3 || return 82
    fi
    command stat "$@"
}
mktemp() {
    if [[ ${!#} == '.yt-dlp-result.XXXXXXXX' ]]; then
        printf 'allocate\n' >&3 || exit 81
        case $RECEIPT_MODE in
            empty) return 0 ;;
            truncated) printf '%s' "$RESULT_FILE_PARENT/.yt-dlp-result.12345678"; return ;;
            failed) printf '%s\n' "$RESULT_FILE_PARENT/.yt-dlp-result.12345678"; return 17 ;;
        esac
    elif [[ ${!#} == '.yt-dlp-path.XXXXXXXX' ]]; then
        if [[ $RECEIPT_MODE == internal ]]; then
            printf 'internal\n' >&3 || exit 83
            printf 'keep' >"$PRIVATE_ARIA2_METADATA/neighbour" || exit 84
            printf '%s\n' "$PRIVATE_ARIA2_METADATA/neighbour"
            return 0
        fi
        printf 'unexpected fallback\n' >&3
        return 82
    fi
    command mktemp "$@"
}
trap cleanup EXIT
prepare_private_work_files
printf 'parent %s\nidentity %s\nlocale %s\n' "$RESULT_FILE_PARENT" "$RESULT_FILE_PARENT_IDENTITY" "$LC_ALL"
'''
        cases = [('', mode) for mode in ('valid', 'empty', 'truncated', 'failed')]
        cases.extend((suffix, 'valid') for suffix in ('\n', '\r', '\nother'))
        for suffix, mode in cases:
            with self.subTest(suffix=suffix, mode=mode), tempfile.TemporaryDirectory(dir=self.root) as work:
                root = Path(work)
                sibling = root / 'dossier été %'
                for directory in (root / 'output', root / 'runtime', sibling):
                    directory.mkdir(mode=0o700)
                parent = root / ('dossier été %' + suffix)
                if suffix:
                    parent.mkdir(mode=0o700)
                (root / 'alias').symlink_to(parent)
                neighbour = parent / '.yt-dlp-result.12345678'
                neighbour.write_bytes(b'untouched')
                with neighbour.open('rb') as original:
                    result = subprocess.run(['bash', '-s'], input=actor.encode(), cwd=root,
                                            env=dict(self.env, LC_ALL='C.UTF-8', RECEIPT_MODE=mode),
                                            capture_output=True, timeout=10)
                    self.assertTrue(neighbour.is_file())
                    self.assertTrue(os.path.samestat(neighbour.lstat(), os.fstat(original.fileno())))
                    self.assertEqual(neighbour.read_bytes(), b'untouched')
                neighbour.unlink()
                if suffix:
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (2, b'', b'Error: the result-file path must not contain line breaks.\n'))
                elif mode != 'valid':
                    self.assertEqual((result.returncode, result.stdout, result.stderr),
                                     (13, b'probe C\nallocate\n',
                                      b'Error: unable to create the temporary result file.\n'))
                else:
                    info = parent.stat()
                    identity = f'{info.st_dev}:{info.st_ino}'.encode('ascii')
                    expected = (b'probe C\nallocate\ndescriptor C\nparent ' + os.fsencode(parent)
                                + b'\nidentity ' + identity + b'\nlocale C.UTF-8\n')
                    self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, b''))
                for directory in (root / 'output', root / 'runtime', parent, sibling):
                    self.assertEqual(list(directory.iterdir()), [], directory)

        result = subprocess.run(['bash', '-s'], input=actor.encode(), cwd=self.root,
                                env=dict(self.env, LC_ALL='C', RECEIPT_MODE='internal'),
                                capture_output=True, timeout=10)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (13, b'internal\n', b'Error: unable to create the internal result-path file.\n'))
        preserved = list((self.root / 'runtime').iterdir())
        self.assertEqual(len(preserved), 1)
        self.assertTrue((preserved[0] / 'neighbour').is_file())
        self.assertEqual((preserved[0] / 'neighbour').read_bytes(), b'keep')
        self.assertEqual(list(self.output.iterdir()), [])

    def test_private_root_records_use_filesystem_bytes(self):
        # Verify the same root list at the consumer, before any lock is opened.
        actor = r'''
source "$COORDINATION_FIXTURE/engine-functions.sh"
PRIVATE_ARIA2_HELPER="$COORDINATION_FIXTURE/helper.py"
mapfile() {
    if [[ ${2:-} != RESOURCE_LOCK_ROOTS ]]; then
        builtin mapfile "$@"
        return
    fi
    if [[ $# != 2 || $1 != -t ]]; then exit 90; fi
    if [[ $COORDINATION_READ_CASE == prefix ]]; then
        builtin mapfile -n 1 "$@" || exit 91
    elif [[ $COORDINATION_READ_CASE == missing-end ]]; then
        builtin mapfile -n 2 "$@" || exit 91
    else
        builtin mapfile "$@" || exit 92
    fi
    printf 'read %s\n' "${RESOURCE_LOCK_ROOTS[0]}" >&2 || exit 93
    if [[ $COORDINATION_READ_CASE == absent ]]; then
        RESOURCE_LOCK_ROOTS[1]="$COORDINATION_FIXTURE/absent"
    fi
    [[ $COORDINATION_READ_CASE != error ]] || return 1
}
acquire_output_lock "$PWD/output/$COORDINATION_READ_CASE"
printf '%s\0' "${RESOURCE_LOCK_ROOTS[@]}" -- "$RESOURCE_LOCK_ROOT" "${RESOURCE_REGISTRY_OPTIONS[@]}"
'''
        for case in ('alias', 'error', 'prefix', 'missing-end', 'absent', 'healthy'):
            with self.subTest(case=case):
                (self.output / case).mkdir()
                before = [set(path.glob('*.lock')) for path in self.registries]
                env = dict(self.env, COORDINATION_READ_CASE=case)
                result = subprocess.run(['bash', '-c', actor], cwd=self.root, env=env,
                                        capture_output=True, timeout=10)
                expected_stderr = b'read ' + os.fsencode(self.registries[0]) + b'\n'
                if case not in ('healthy', 'alias'):
                    expected_stderr += b'Error: unable to authenticate every historical coordination directory; refusing admission.\n'
                self.assertEqual(result.stderr, expected_stderr)
                roots = self.registries[:1] if case == 'alias' else self.registries
                self.assertTrue(all(path.is_dir() for path in roots))
                locks = [len(set(path.glob('*.lock')) - old)
                         for path, old in zip(self.registries, before, strict=True)]
                if case in ('healthy', 'alias'):
                    args = [] if case == 'alias' else ['--registry', roots[1]]
                    expected = b''.join(os.fsencode(value) + b'\0' for value in [*roots, '--', roots[0], *args])
                    self.assertEqual((result.returncode, result.stdout), (0, expected))
                    self.assertEqual(locks, [1, 0] if case == 'alias' else [1, 1])
                else:
                    self.assertEqual((result.returncode, result.stdout, locks), (73, b'', [0, 0]))

        runtime = self.root / 'été'
        runtime.mkdir(mode=0o700)
        leaf = self.registries[0].name
        sibling = self.root / 't' / leaf
        sibling.mkdir(mode=0o700, parents=True)
        for encoding in ('utf-8', 'ascii:ignore', 'utf-16'):
            for action, expected in (('private-root', [runtime / leaf]), ('coordination-roots', self.registries)):
                with self.subTest(encoding=encoding, action=action):
                    result = subprocess.run([sys.executable, '-B', str(self.root / 'helper.py'), action],
                                            env=dict(self.env, XDG_RUNTIME_DIR=str(runtime), PYTHONIOENCODING=encoding),
                                            capture_output=True, timeout=10)
                    self.assertEqual((result.returncode, result.stderr), (0, b''))
                    self.assertTrue(all(path.is_dir() for path in expected))
                    self.assertEqual(result.stdout, b''.join(os.fsencode(path) + b'\n' for path in expected))
        command = [sys.executable, '-B', str(self.root / 'helper.py')]
        refused = subprocess.run([*command, 'coordination-roots'],
                                 env=dict(self.env, COORDINATION_PROBE_FAILURE='fallback'),
                                 capture_output=True, timeout=10)
        self.assertEqual((refused.returncode, refused.stdout), (70, b''))
        self.assertIn(b'INJECTED_PROBE_ENOSPC', refused.stderr)
        self.assertIn(b'[IO_ERROR]', refused.stderr)
        with open('/dev/full', 'wb') as sink:
            failed = subprocess.run([*command, 'private-root'], env=self.env, stdout=sink,
                                    stderr=subprocess.PIPE, timeout=10)
        self.assertEqual(failed.returncode, 70)
        self.assertIn(b'[IO_ERROR]', failed.stderr)
        self.assertIn(f'errno={errno.ENOSPC}'.encode(), failed.stderr)

    @staticmethod
    def stop_actor_group(process):
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)

    def launch(self, name='same-media.mp4', *, old=False, probe='', save='', barrier=False, alias=False, stat_failure=''):
        label = len(self.actors)
        diagnostic = self.root / f'actor-{label}.stderr'
        with diagnostic.open('wb') as stream:
            process = subprocess.Popen(['bash', str(self.root / 'actor.sh')],
                env=dict(self.env, COORDINATION_NAME=name,
                         COORDINATION_OUTPUT=str(self.alias / '.' if alias else self.output),
                         COORDINATION_OLD_RESOLVER=str(int(old)), COORDINATION_PROBE_FAILURE=probe,
                         COORDINATION_SAVE_FAILURE=save, COORDINATION_ACTIVATION_BARRIER=str(int(barrier)),
                         COORDINATION_STAT_FAILURE=stat_failure),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stream, start_new_session=True)
            # Own the child before closing the diagnostic file. unittest runs
            # every registered cleanup even if a different actor or pipe fails.
            for pipe in (process.stdout, process.stdin):
                if pipe is not None:
                    self.addCleanup(pipe.close)
            self.addCleanup(process.wait, timeout=5)
            self.addCleanup(self.stop_actor_group, process)
            self.assertIsNotNone(process.stdout)
            self.assertIsNotNone(process.stdin)
        actor = {'process': process, 'diagnostic': diagnostic, 'lines': []}
        self.actors.append(actor)
        return actor

    def line(self, actor, prefix):
        process = actor['process']
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            deadline = time.monotonic() + 10
            raw = bytearray()
            while not raw.endswith(b'\n'):
                remaining = deadline - time.monotonic()
                self.assertTrue(remaining > 0 and selector.select(remaining), f'fixture barrier absent: {prefix}')
                chunk = process.stdout.read1(1)
                self.assertTrue(chunk, f'fixture barrier ended before newline: {prefix}')
                raw.extend(chunk)
            self.assertLessEqual(time.monotonic(), deadline, f'fixture barrier absent: {prefix}')
        line = raw.decode()
        actor['lines'].append(line)
        self.assertTrue(line.startswith(prefix), 'Unexpected coordination fixture barrier prefix')
        return line.rstrip('\n')

    def admitted(self, actor):
        path = Path(self.line(actor, 'ADMITTED|').split('|', 1)[1])
        actor['state_path'] = path
        actor['state'] = json.loads(path.read_text())
        return actor

    def finish(self, actor, expected=0, *, release=False):
        data = b'exit\n' if release else None
        output, _ = actor['process'].communicate(data, timeout=10)
        if expected:
            self.assertNotIn(b'ADMITTED|', output)
        self.assertEqual(actor['process'].returncode, expected, 'Unexpected coordination actor exit status')
        return output

    def checkpoints(self, family=None):
        rows = {}
        for registry in self.registries:
            for path in registry.glob('resources-*/*.resume.json'):
                record = json.loads(path.read_text())
                if family is None or record['family'] == family:
                    rows[path] = record
        return rows

    def history(self, index):
        registry = self.registries[index]
        registry.mkdir(mode=0o700, exist_ok=True)
        key = hashlib.sha256(os.fsencode(str(self.output)) + b'\0').hexdigest()
        return registry / (key + '.lock')

    def helper(self, *arguments, expected=0, save=''):
        result = subprocess.run([sys.executable, '-I', '-B', str(self.root / 'helper.py'), *arguments],
                                env=dict(self.env, COORDINATION_SAVE_FAILURE=save),
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, expected, result.stderr.decode())
        return result

    def test_barrier_requires_its_complete_line_before_the_deadline(self):
        # A selector can report the first byte while a BufferedReader still
        # needs another delivery for LF. Model both delivery times explicitly.
        for case in ('on-time', 'late', 'late-read', 'unterminated', 'unavailable', 'wrong-prefix'):
            with self.subTest(case=case):
                now = 0.0
                due = None
                prefix = b'WRONG|7' if case == 'wrong-prefix' else b'ACTIVATED|7'
                remaining = bytearray(prefix)
                first_budget = None
                consumed = []

                def pending(timeout):
                    nonlocal first_budget, now, due
                    self.assertGreater(timeout, 0)
                    if first_budget is None:
                        first_budget = timeout
                        if case == 'unavailable':
                            now += timeout
                            return []
                        now += timeout / 2
                        due = timeout * (1.25 if case == 'late' else .75)
                    if remaining or case == 'unterminated':
                        return [True]
                    if due is None:
                        self.fail('missing delivery time for the barrier suffix')
                    if now + timeout < due:
                        now += timeout
                        return []
                    now = due
                    remaining.extend(b'\n')
                    return [True]

                def read_one(count):
                    nonlocal now
                    self.assertEqual(count, 1)
                    result = bytes(remaining[:1])
                    del remaining[:1]
                    consumed.append(result)
                    if result == b'\n' and case == 'late-read':
                        if first_budget is None:
                            self.fail('read before the first selector wait')
                        now += first_budget / 2
                    return result

                def buffered_line():
                    nonlocal now
                    # One unbounded call waits for the late LF or returns an
                    # unterminated prefix on EOF, exactly like BufferedReader.
                    if first_budget is None or due is None:
                        self.fail('buffered read without a scheduled delivery')
                    now = first_budget * 1.25 if case == 'late-read' else due
                    return prefix + (b'' if case == 'unterminated' else b'\n')

                reader = mock.Mock(read1=read_one, readline=buffered_line)
                actor = {'process': mock.Mock(stdout=reader), 'lines': [],
                         'diagnostic': self.root / 'diagnostic'}
                actor['diagnostic'].touch()
                with mock.patch.object(selectors, 'DefaultSelector') as make_selector, \
                        mock.patch.object(time, 'monotonic', side_effect=lambda: now):
                    selector = make_selector.return_value.__enter__.return_value
                    selector.select.side_effect = pending
                    if case in ('late', 'late-read', 'unavailable'):
                        with self.assertRaisesRegex(AssertionError, 'fixture barrier absent: ACTIVATED'):
                            self.line(actor, 'ACTIVATED|')
                    elif case == 'unterminated':
                        with self.assertRaisesRegex(AssertionError, 'fixture barrier ended before newline: ACTIVATED'):
                            self.line(actor, 'ACTIVATED|')
                    elif case == 'wrong-prefix':
                        with self.assertRaisesRegex(AssertionError, 'Unexpected coordination fixture barrier prefix'):
                            self.line(actor, 'ACTIVATED|')
                        self.assertTrue(actor['lines'] == ['WRONG|7\n'], 'The rejected barrier record was not retained')
                    else:
                        self.assertEqual(self.line(actor, 'ACTIVATED|'), 'ACTIVATED|7')
                selector.register.assert_called_once_with(reader, selectors.EVENT_READ)
                if case == 'late':
                    self.assertTrue(consumed, 'late suffix was not preceded by a real prefix')
                    if due is None:
                        self.fail('late suffix was not scheduled')
                    self.assertLess(now, due, 'the timeout consumed the late LF')
                if case == 'late-read':
                    self.assertEqual(consumed[-1:], [b'\n'], 'late LF was not inspected')
                if case == 'unterminated':
                    self.assertEqual(consumed[-1:], [b''], 'EOF was not inspected')

        first, second = os.pipe()
        with os.fdopen(first, 'rb') as source, os.fdopen(second, 'wb') as writer:
            writer.write(b'ACTIVATED|7\nADMITTED|ok\n')
            writer.flush()
            diagnostic = self.root / 'actual-pipe.stderr'
            diagnostic.write_bytes(b'\xff')
            actor = {'process': mock.Mock(stdout=source), 'lines': [], 'diagnostic': diagnostic}
            self.assertEqual(self.line(actor, 'ACTIVATED|'), 'ACTIVATED|7')
            self.assertEqual(self.line(actor, 'ADMITTED|'), 'ADMITTED|ok')

    def test_legacy_exclusive_locks_in_both_roots_and_launch_orders(self):
        for index in (0, 1):
            with self.subTest(root=index), self.history(index).open('a') as legacy:
                fcntl.flock(legacy, fcntl.LOCK_EX | fcntl.LOCK_NB)
                rejected = self.launch()
                self.finish(rejected, 75)
                self.assertIn('already using the destination', rejected['diagnostic'].read_text())
            owner = self.admitted(self.launch())
            for other in (0, 1):
                with self.history(other).open('a') as legacy:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(legacy, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.finish(owner, release=True)

    def test_probe_failure_never_splits_from_either_old_owner(self):
        for old_fallback in (False, True):
            with self.subTest(old_fallback=old_fallback):
                owner = self.admitted(self.launch(old=True, probe='primary' if old_fallback else ''))
                for failed_root in ('primary', 'fallback'):
                    rejected = self.launch(probe=failed_root, alias=True)
                    self.finish(rejected, 73)
                    self.assertTrue(b'INJECTED_PROBE_ENOSPC' in rejected['diagnostic'].read_bytes().splitlines(),
                                    'The rejected client did not report the injected probe ENOSPC')
                    self.assertIsNone(owner['process'].poll())
                    records = self.checkpoints('same-media')
                    self.assertEqual(sum(row['active'] for row in records.values()), 1)
                self.finish(owner, release=True)

    def test_unreadable_lock_identities_refuse_before_admission_and_preserve_owner(self):
        message = 'Error: unable to acquire the media resource reservation safely.'
        # Return failure after consuming a real key. An ordinary EOF has no key.
        inject = r'''
read() {
    if [[ $# == 3 && $1 == -r && $2 == lock_mode && $3 == lock_key &&
          $registry == "$COORDINATION_DROP_ROOT" ]]; then
        builtin read "$@" || exit 91
        [[ $lock_mode == exclusive && $lock_key =~ ^[0-9a-f]{64}$ ]] || exit 92
        printf 'DROPPED_KEY\n' >&2 || exit 93
        return 1
    fi
    builtin read "$@"
}
'''
        anchor = 'acquire_resource_reservations\n'
        self.assertEqual(ACTOR.count(anchor), 1)
        (self.root / 'actor.sh').write_text(ACTOR.replace(anchor, inject + anchor))
        for index, registry in enumerate(self.registries):
            with self.subTest(dropped_key=index), mock.patch.dict(self.env, COORDINATION_DROP_ROOT=str(registry)):
                actor = self.launch(f'family-{index}.mp4')
                process = actor['process']
                output, _ = process.communicate(timeout=10)
                diagnostics = actor['diagnostic'].read_text().splitlines()
                self.assertEqual(diagnostics.count('DROPPED_KEY'), 1)
                self.assertEqual(diagnostics.count(message), 1)
                self.assertEqual((process.returncode, b'ADMITTED|' in output), (73, False))
                self.assertEqual(self.checkpoints(), {})

        (self.root / 'actor.sh').write_text(ACTOR)
        owner = self.admitted(self.launch())
        before = {path: path.read_bytes() for path in self.checkpoints()}
        for kind in ('historical', 'fine'):
            for view in ('opened', 'visible'):
                fault = f'{kind}-{view}'
                with self.subTest(fault=fault), mock.patch.dict(self.env, LC_ALL='C.UTF-8'):
                    rejected = self.launch(stat_failure=fault)
                    self.finish(rejected, 73)
                    diagnostics = rejected['diagnostic'].read_text().splitlines()
                    markers = [line for line in diagnostics if line.startswith('INJECTED_LOCK_STAT_FAILURE|')]
                    self.assertEqual(markers, [f'INJECTED_LOCK_STAT_FAILURE|{fault}|C'])
                    self.assertEqual(diagnostics.count(message), int(kind == 'fine'))
                    self.assertEqual({path: path.read_bytes() for path in self.checkpoints()}, before)
                    self.assertIsNone(owner['process'].poll())
                    for registry in self.registries:
                        with (registry / f"resource-{owner['state']['key']}.lock").open('a') as lock:
                            with self.assertRaises(BlockingIOError):
                                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.finish(self.launch(), 75)
        self.finish(owner, release=True)
        if os.geteuid() != 0:
            # Exercise the real append failure after the original owner has left.
            lock = self.registries[0] / f"resource-{owner['state']['key']}.lock"
            with lock.open('rb') as original:
                saved = os.fstat(original.fileno())
                before = {path: path.read_bytes() for path in self.checkpoints()}
                lock.chmod(0o400)
                try:
                    rejected = self.launch()
                    self.finish(rejected, 73)
                    self.assertTrue(os.path.samestat(saved, lock.lstat()))
                    self.assertEqual({path: path.read_bytes() for path in self.checkpoints()}, before)
                    diagnostics = rejected['diagnostic'].read_text().splitlines()
                    self.assertEqual(diagnostics.count(message), 1)
                    self.assertEqual(diagnostics[-1], message)
                finally:
                    os.fchmod(original.fileno(), stat.S_IMODE(saved.st_mode))
        healthy = self.admitted(self.launch())
        self.finish(healthy, release=True)

    def test_checkpoint_aware_single_registry_clients_in_both_orders_and_roots(self):
        for old_fallback in (False, True):
            old_options = {'old': True, 'probe': 'primary' if old_fallback else ''}
            for old_first in (False, True):
                with self.subTest(old_fallback=old_fallback, old_first=old_first):
                    first_options = old_options if old_first else {}
                    second_options = {} if old_first else old_options
                    owner = self.admitted(self.launch(**first_options))
                    records = self.checkpoints('same-media')
                    active = {path for path, row in records.items() if row['active']}
                    self.assertEqual(len(active), 1 if old_first else 2)
                    if old_first:
                        self.assertTrue(next(iter(active)).is_relative_to(self.registries[int(old_fallback)]))
                    rejected = self.launch(alias=True, **second_options)
                    self.finish(rejected, 75)
                    self.assertIn('currently reserved', rejected['diagnostic'].read_text())
                    independent = self.admitted(self.launch('independent.mp4', **second_options))
                    self.assertIsNone(owner['process'].poll())
                    self.finish(independent, release=True)
                    self.assertIsNone(owner['process'].poll())
                    self.finish(owner, release=True)

    def test_primary_recovers_while_old_fallback_owner_is_alive(self):
        owner = self.admitted(self.launch(old=True, probe='primary'))
        self.assertTrue(any(path.is_relative_to(self.registries[1]) for path in self.checkpoints()))
        rejected = self.launch(alias=True)
        self.finish(rejected, 75)
        self.assertIn('currently reserved', rejected['diagnostic'].read_text())
        self.assertIsNone(owner['process'].poll())
        self.finish(owner, release=True)
        healthy = self.admitted(self.launch())
        self.assertEqual(len(self.checkpoints()), 2)
        self.finish(healthy, release=True)

    def test_independent_siblings_coexist_with_all_locks_retained(self):
        left = self.admitted(self.launch('family.a.mp4'))
        right = self.admitted(self.launch('family.b.mp4', alias=True))
        self.finish(self.launch('family.mp4'), 75)
        for actor in (left, right):
            records = self.checkpoints(actor['state']['family'])
            self.assertEqual(len(records), 2)
            self.assertEqual({row['transaction'] for row in records.values()}, {actor['state']['transaction']})
            self.assertTrue(all(row['active'] for row in records.values()))
            for registry in self.registries:
                with (registry / f"resource-{actor['state']['key']}.lock").open('a') as lock:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.finish(left, release=True)
        self.assertIsNone(right['process'].poll())
        self.finish(right, release=True)

    def test_active_fallback_checkpoint_survives_crash_and_refuses_admission(self):
        owner = self.admitted(self.launch(old=True, probe='primary'))
        before = {path: path.read_bytes() for path in self.checkpoints()}
        owner['process'].kill()
        self.finish(owner, -signal.SIGKILL)
        rejected = self.launch()
        self.finish(rejected, 75)
        self.assertIn('unconfirmed shutdown', rejected['diagnostic'].read_text())
        self.assertEqual({path: path.read_bytes() for path in before}, before)

    def test_malformed_other_checkpoint_is_not_absence(self):
        self.env['COORDINATION_TRACE_NATIVE'] = '1'
        probes = self.root / 'native-probes'
        owner = self.admitted(self.launch())
        self.finish(owner, release=True)
        self.assertEqual(probes.read_bytes(), b'native\n')
        records = self.checkpoints()
        primary, = (path for path in records if path.is_relative_to(self.registries[0]))
        fallback, = (path for path in records if path.is_relative_to(self.registries[1]))

        def check_refusal(status):
            before = {path: path.read_bytes() for path in records}
            rejected = self.launch()
            self.finish(rejected, status)
            # Cleanup can repeat the read failure after an unrelated admission error.
            diagnostic = rejected['diagnostic'].read_text()
            headline = diagnostic.partition('\n')[0]
            if status == 65:
                self.assertEqual(headline, 'Error: [PLAN_INVALID] unable to read valid JSON from resource ownership')
                self.assertNotIn('[RESOURCE_BUSY]', diagnostic)
            else:
                self.assertTrue(headline.startswith('Error: [RESOURCE_BUSY] '))
            self.assertEqual({path: path.read_bytes() for path in records}, before)
            self.assertEqual(probes.read_bytes(), b'native\n')

        original = fallback.read_bytes()
        fallback.write_text('{invalid JSON')
        check_refusal(65)
        # Activating the first record must not hide an unreadable second inventory.
        primary.write_text(json.dumps(dict(records[primary], active=True)))
        check_refusal(65)
        fallback.write_bytes(original)
        check_refusal(75)

    def test_failed_preflight_cannot_claim_new_files_at_cleanup(self):
        for phase in ('fail', 'last'):
            with self.subTest(phase=phase):
                name = f'{phase}-transfer.mp4'
                partial = self.output / f'{name}.part'
                with mock.patch.dict(self.env, COORDINATION_REVOKE=phase, COORDINATION_NEW_PART='1'):
                    refused = self.launch(name)
                self.finish(refused, expected=65 if phase == 'last' else 70)
                self.assertIn('INJECTED_REVOCATION_FAILURE', refused['diagnostic'].read_text())
                self.assertEqual(partial.read_bytes(), b'other writer')
                records = list(self.checkpoints(Path(name).stem).values())
                self.assertEqual(len(records), 2)
                self.assertTrue(all(not row['active'] for row in records))
                retry = self.launch(name)
                self.finish(retry, expected=1)
                self.assertTrue(all(row['binding'] is None for row in records))
                self.assertIn('ambiguous media resources', retry['diagnostic'].read_text())
                self.assertEqual(partial.read_bytes(), b'other writer')

    def test_failed_preflight_preserves_unchanged_resume(self):
        owner = self.admitted(self.launch())
        partial = self.output / 'same-media.mp4.part'
        partial.write_bytes(b'previous transfer')
        self.finish(owner, release=True)
        with mock.patch.dict(self.env, COORDINATION_REVOKE='fail'):
            refused = self.launch()
        self.finish(refused, expected=70)
        self.assertIn('INJECTED_REVOCATION_FAILURE', refused['diagnostic'].read_text())
        retry = self.admitted(self.launch())
        self.assertIn(partial.name, retry['state']['owned'])
        self.finish(retry, release=True)
        self.assertEqual(partial.read_bytes(), b'previous transfer')

    def test_passive_checkpoint_only_in_fallback_authorizes_exact_resume(self):
        owner = self.admitted(self.launch(old=True, probe='primary'))
        partial = self.output / 'same-media.mp4.part'
        partial.write_bytes(b'owned synthetic partial')
        self.finish(owner, release=True)
        self.assertTrue(b'INJECTED_PROBE_ENOSPC' in owner['diagnostic'].read_bytes().splitlines(),
                        'The historical primary probe did not inject ENOSPC')
        records = self.checkpoints()
        self.assertEqual(len(records), 1)
        path, record = next(iter(records.items()))
        self.assertTrue(path.is_relative_to(self.registries[1]), 'Expected the checkpoint in the fallback registry')
        self.assertIs(record['active'], False)
        resumed = self.admitted(self.launch())
        self.assertIn(partial.name, resumed['state']['owned'])
        self.assertEqual(len(self.checkpoints()), 2)
        self.assertTrue(all(row['active'] for row in self.checkpoints().values()))
        self.assertEqual(partial.read_bytes(), b'owned synthetic partial')
        self.finish(resumed, release=True)

        # A second cleanup of the same transaction cannot adopt a later edit.
        before = {path: path.read_bytes() for path in self.checkpoints()}
        self.assertEqual(len(before), 2)
        for data in before.values():
            saved = json.loads(data)
            self.assertIs(saved['active'], False)
            self.assertIsNotNone(saved['binding'])
            self.assertEqual(saved['transaction'], resumed['state']['transaction'])
            self.assertEqual(saved['owned'], resumed['state']['owned'])
        partial.write_bytes(b'other writer')
        state = self.root / 'saved-state.json'
        state.write_text(json.dumps(resumed['state']))
        state.chmod(0o600)
        command = ('resource-state', '--state', state, '--registry', self.registries[0],
                   '--registry', self.registries[1], '--action')
        self.helper(*command, 'save')
        with self.subTest(check='passive checkpoints'):
            self.assertEqual({path: path.read_bytes() for path in self.checkpoints()}, before)
        state.write_text(json.dumps(dict(resumed['state'], transaction='f' * 64, owned={})))
        refused = self.helper(*command, 'admit', expected=1)
        self.assertIn(b'not an authorized resume', refused.stderr)
        self.assertEqual(partial.read_bytes(), b'other writer')

    def test_foreign_transaction_cleanup_cannot_passivate_any_owner(self):
        owner = self.admitted(self.launch())
        records = self.checkpoints()
        for registry in self.registries:
            rows = [row for path, row in records.items() if path.is_relative_to(registry)]
            self.assertEqual(len(rows), 1)
            self.assertIs(rows[0]['active'], True)
            self.assertEqual(rows[0]['transaction'], owner['state']['transaction'])
        before = {path: path.read_bytes() for path in records}
        foreign = dict(owner['state'], transaction='f' * 64)
        self.assertNotEqual(foreign['transaction'], owner['state']['transaction'])
        state = self.root / 'foreign-state.json'
        state.write_text(json.dumps(foreign))
        state.chmod(0o600)
        self.helper('resource-state', '--state', str(state), '--action', 'save',
                    '--registry', str(self.registries[0]), '--registry', str(self.registries[1]))
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.finish(owner, release=True)

    def test_completed_record_in_other_root_vetoes_a_matching_resume(self):
        owner = self.admitted(self.launch())
        partial = self.output / 'same-media.mp4.part'
        partial.write_bytes(b'completed synthetic resource')
        # The historical split could leave different passive histories. Produce
        # both with the real serializer: fallback says completed, primary only
        # owns these unchanged bytes. The latter alone must not grant resume.
        self.helper('resource-state', '--state', str(owner['state_path']), '--action', 'save',
                    '--registry', str(self.registries[1]), '--completed-path', str(partial))
        self.finish(owner, release=True)
        records = self.checkpoints()
        self.assertEqual(len(records), 2)
        self.assertEqual({row['completed'] for row in records.values()}, {'', partial.name})
        completed = next(path for path, row in records.items() if row['completed'])
        original = completed.read_bytes()
        for marker in ([partial.name], None, True, 'sub/path', '..'):
            with self.subTest(completed=marker):
                completed.write_text(json.dumps(dict(records[completed], completed=marker)))
                unchanged = {path: path.read_bytes() for path in records}
                refused = self.launch()
                self.finish(refused, 65)
                self.assertIn('invalid resource ownership checkpoint', refused['diagnostic'].read_text())
                self.assertEqual({path: path.read_bytes() for path in records}, unchanged)
                self.assertEqual(partial.read_bytes(), b'completed synthetic resource')
        completed.write_bytes(original)
        before = {path: path.read_bytes() for path in records}
        rejected = self.launch()
        self.finish(rejected, 1)
        self.assertIn('final media destination already exists', rejected['diagnostic'].read_text())
        self.assertEqual({path: path.read_bytes() for path in records}, before)
        self.assertEqual(partial.read_bytes(), b'completed synthetic resource')

    def test_published_name_survives_a_failed_completion_event(self):
        # Force a separate workspace but keep the publisher, both registries
        # and the final destination check real. Lose stdout only after that check.
        shim = """
if sys.argv[1:2] == ['media-local-safe']:
    print('workspace')
    sys.exit(0)
if sys.argv[1:] == ['private-root', '--disk']:
    print(root / 'home')
    sys.exit(0)
"""
        (self.root / 'helper.py').write_text(HELPER_SHIM.replace('raise SystemExit(m.main())',
                                                                shim + 'raise SystemExit(m.main())'))
        script = self.root / 'engine-functions.sh'
        script.write_text(script.read_text().replace('normalize_path_record() {', 'real_normalize_path_record() {'))
        actor = ACTOR.replace("RESULT_FILE=''", 'RESULT_FILE=$COORDINATION_FIXTURE/result')
        actor = actor.replace('\nprepare_output_directory\n', '\nprepare_output_directory >/dev/null\n')
        (self.root / 'actor.sh').write_text(actor + r'''
MACHINE_PROGRESS=true
file=$OUTPUT_DIR/$COORDINATION_NAME
printf 'validated\n' >"$file"
printf '%s\n' "$file" >"$PATH_RECORD_FD_PATH"
validate_final_media_file() { [[ $1 == "$file" && $2 == video && -s $1 ]]; }
run_supervised_command() {
    [[ $5 == publish-media ]] || exit 81
    "$@"
    DOWNLOAD_STATUS=$?
}
normalize_path_record() {
    real_normalize_path_record "$@" || return 1
    [[ $2 == "$FINAL_OUTPUT_DIR" && $2 != "$OUTPUT_DIR" ]] || exit 82
    exec >/dev/full
}
validate_and_publish_result
''')
        owner = self.admitted(self.launch())
        self.assertNotEqual(owner['state']['output'], owner['state']['final'])
        output = self.finish(owner, 1, release=True)
        self.assertTrue(output.endswith(b'YTDLP_POSTPROCESS|started|MediaPublication\n'), output)
        self.assertFalse(os.path.lexists(self.root / 'result'))
        media = self.output / 'same-media.mp4'
        self.assertEqual(media.read_bytes(), b'validated\n')
        records = self.checkpoints()
        self.assertEqual(len(records), 2)
        for row in records.values():
            self.assertIs(row['active'], False)
            self.assertIsNone(row['binding'])
            self.assertEqual(row['owned'], {})
            self.assertEqual(row['completed'], media.name)

    def test_interrupted_sharing_cannot_readmit_converted_audio(self):
        """Extraction may change the reserved extension before the final access check."""
        actor = ACTOR.replace('MODE=video', 'MODE=audio').replace("'ext': 'mp4'", "'ext': 'webm'")
        actor = actor.replace("RESULT_FILE=''", 'RESULT_FILE=$COORDINATION_FIXTURE/result')
        (self.root / 'actor.sh').write_text(actor + r'''
converted="$OUTPUT_DIR/${COORDINATION_NAME%.webm}.opus"
printf '%s\n' "$converted" >"$PATH_RECORD_FD_PATH"
validate_final_media_file() {
    [[ $1 == "$converted" && $2 == audio && -s $1 ]]
}
validate_and_publish_result
''')
        receipt = self.root / 'result'
        for scenario in ('present', 'moved', 'normal'):
            with self.subTest(scenario=scenario):
                self.env['COORDINATION_SHARE_TERM'] = scenario
                name = scenario + '.webm'
                owner = self.admitted(self.launch(name))
                self.assertEqual(owner['state']['final_name'], name)
                self.assertTrue(owner['state']['binding'])
                audio = self.output / (scenario + '.opus')
                audio.write_bytes(b'converted audio')
                audio.chmod(0o600)
                interrupted = scenario != 'normal'
                self.finish(owner, 143 if interrupted else 0, release=True)
                diagnostic = owner['diagnostic'].read_text()
                self.assertEqual(diagnostic.count('INJECTED_SHARE_TERM'), int(interrupted))
                if interrupted:
                    self.assertFalse(os.path.lexists(receipt))
                else:
                    self.assertEqual(receipt.read_bytes(), os.fsencode(audio) + b'\n')
                    self.assertEqual(stat.S_IMODE(audio.stat().st_mode), 0o644)
                    receipt.rename(self.root / 'confirmed')
                records = self.checkpoints(owner['state']['family'])
                self.assertEqual(len(records), 2)
                if scenario == 'moved':
                    self.assertIn('completed media disappeared', diagnostic)
                    self.assertIn('checkpoint failed', diagnostic)
                    self.assertFalse(audio.exists())
                    (self.root / 'held').rename(audio)
                else:
                    self.assertNotIn('checkpoint failed', diagnostic)
                before = {path: path.read_bytes() for path in records}
                repeated = self.launch(name)
                self.finish(repeated, 1)
                self.assertIn('final media destination already exists', repeated['diagnostic'].read_text())
                self.assertEqual({path: path.read_bytes() for path in records}, before)
                for row in records.values():
                    self.assertIs(row['active'], False)
                    self.assertEqual(row['completed'], audio.name)
                    if scenario == 'moved':
                        self.assertIsNone(row['binding'])
                self.assertEqual(audio.read_bytes(), b'converted audio')

    def test_term_between_activations_only_checkpoints_its_own_commits(self):
        interrupted = self.launch(barrier=True)
        helper_pid = int(self.line(interrupted, 'ACTIVATED|').split('|')[1])
        before = self.checkpoints()
        self.assertEqual(len(before), 1)
        self.assertTrue(next(iter(before.values()))['active'])
        # The child identifies itself at the held post-commit barrier. TERM
        # prevents the second activation; Bash then runs its registered cleanup.
        os.kill(helper_pid, signal.SIGTERM)
        self.finish(interrupted, 143)
        after = self.checkpoints()
        self.assertEqual(set(after), set(before))
        self.assertTrue(all(not row['active'] for row in after.values()))
        self.assertEqual({row['transaction'] for row in before.values()},
                         {row['transaction'] for row in after.values()})
        retry = self.admitted(self.launch())
        self.finish(retry, release=True)

    def test_cleanup_warning_failure_preserves_wait_checkpoint_and_status(self):
        """A lost diagnostic cannot release ownership early or interrupt EXIT."""
        actor = r'''
source ./engine-functions.sh
fault=$1
PRIVATE_ARIA2_HELPER=fixture
RESOURCE_STATE_ACTIVE=true
MEDIA_WORKSPACE=media
case $fault in
    shutdown) DOWNLOAD_WORKER_PGID=synthetic ;;
    remux) HLS_REMUX_TMP=output/foreign ;;
    descriptor) HLS_REMUX_FD=invalid ;;
esac
signal_download_worker() { printf 'signal %s\n' "$@"; }
download_group_is_current() { printf 'identity-lost\n'; return 1; }
wait_for_download_exit() {
    printf 'wait %s\n' "$@"
    [[ $1 == 10 ]]
}
python3() {
    [[ $1 == -I && $2 == -B && $3 == fixture ]] || exit 97
    printf '%s\n' "$4"
    [[ $4 != "$fault" ]]
}
trap cleanup EXIT
exit "$2"
'''
        with ExitStack() as stack:
            full = stack.enter_context(open('/dev/full', 'wb', buffering=0))
            reader, writer = os.pipe()
            stack.callback(os.close, writer)
            os.close(reader)
            for fault, status, warning in (
                ('shutdown', 143, b'Warning: command group leader identity was lost; shutdown is '
                                  b'unconfirmed and group signaling is forbidden.\n'
                                  b'Warning: command shutdown could not be confirmed; '
                                  b'preserving active temporary files.\n'
                                  b'Warning: retaining reservation descriptors until consumers stop.\n'),
                ('resource-state', 75, b'Warning: resource ownership checkpoint failed. '
                                       b'This media may remain reserved in this folder.\n'),
                ('cleanup-workspace', 73, b'Warning: local media workspace cleanup was incomplete: media\n'),
                ('remux', 74, b'Warning: preserving a changed temporary MKV remux: output/foreign\n'),
                ('descriptor', 76, b'Warning: unable to close the authenticated MKV remux descriptor.\n'),
            ):
                expected = b'resource-state\n'
                if fault != 'remux':
                    expected += b'cleanup-workspace\n'
                if fault == 'shutdown':
                    expected = (b'signal TERM\nwait 30\nsignal KILL\nwait 20\n'
                                b'identity-lost\nwait 10\n' + expected)
                for sink, target in (('normal', subprocess.PIPE), ('full', full), ('broken-pipe', writer)):
                    with self.subTest(fault=fault, sink=sink):
                        if fault == 'remux':
                            foreign = self.output / 'foreign'
                            foreign.write_bytes(b'preserve')
                            original = foreign.lstat()
                        result = subprocess.run(
                            ['bash', '-c', actor, 'cleanup-actor', fault, str(status)],
                            cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=target, timeout=10, check=False,
                        )
                        self.assertEqual((result.returncode, result.stdout), (status, expected))
                        if fault == 'remux':
                            self.assertTrue(os.path.samestat(original, foreign.lstat()))
                            self.assertEqual(foreign.read_bytes(), b'preserve')
                        if sink == 'normal':
                            self.assertEqual(result.stderr, warning)

    def test_gui_cleanup_survives_lost_warning_output(self):
        """A warning cannot interrupt either child shutdown or private URL removal."""
        (self.root / 'gui-functions.sh').write_text(gui_dialog_functions(), encoding='utf-8')
        actor = r'''
source ./gui-functions.sh
TEMP_DIR=$1
STATE_DIR=$PWD
LOG_FILE=$TEMP_DIR/live.log
exec 3>&1
if [[ $3 == closed ]]; then exec 2>&-; fi
# Do not signal a real process. Observe both stop attempts independently.
signal_gui_children() { printf '%s\n' "$1"; }
stop_worker() { printf 'worker\n'; return 1; }
stop_gui_children() { printf 'gui\n'; return 1; }
mktemp() {
    [[ $# == 2 && $1 == "--tmpdir=$TEMP_DIR" && $2 == log-snapshot.XXXXXX ]] || exit 81
    printf 'snapshot\n' >&3
    return 71
}
if [[ $2 == active ]]; then WORKER_PID=synthetic; ZENITY_PID=synthetic; fi
trap cleanup EXIT
if [[ $2 == state-mode ]]; then
    STATE_DIR=$TEMP_DIR/state
    mkdir -m 750 -- "$STATE_DIR"
    retain_sanitized_log
    # EXIT must not retry even though the directory is now private.
    chmod 700 -- "$STATE_DIR"
elif [[ $2 == state-stat ]]; then
    stat() {
        if [[ $# == 4 && $1 == -c && $2 == '%d:%i' && $4 == "$STATE_DIR" ]]; then
            printf 'identity\n' >&3
            return 74
        fi
        command stat "$@"
    }
elif [[ $2 == empty ]]; then
    : >"$LOG_FILE"
fi
if [[ $2 == log-open ]]; then
    SCRIPT_DIR=$PWD
    ARTE_CATALOG_FILE=$TEMP_DIR/catalogue
    LOG_FILE=$TEMP_DIR
    python3() { printf 'unexpected selector\n' >&3; return 77; }
    mv() { printf 'unexpected move\n' >&3; return 42; }
    run_zenity_capture() {
        [[ $2 == --error && $4 == '--text=Unable to open the private track selection log.' ]] || exit 85
        printf 'log-open\n' >&3
        ZENITY_STATUS=1
    }
    update_arte_choice "$TEMP_DIR/state" "$TEMP_DIR/draft" auto auto '' ''
    exit 86
fi
if [[ $2 == cancel ]]; then
    ZENITY_COMMAND=(false)
    PROGRESS_PIPE=$TEMP_DIR/channel PROGRESS_MONITOR=/dev/null PROGRESS_PROFILE=video
    mkfifo -m 600 "$PROGRESS_PIPE" || exit 81
    PROGRESS_DIALOG_ERROR_FILE=/dev/null PROGRESS_MONITOR_ERROR_FILE=/dev/null
    WORKER_PID=synthetic RESULT_FILE=$TEMP_DIR/result OUTPUT_DIR=$PWD
    stop_gui_children() {
        wait "${PROGRESS_MONITOR_PID}" || exit 82
        PROGRESS_MONITOR_PID=''
        printf 'monitor\n'
    }
    wait_for_worker_exit() { [[ $1 == 2 ]] || exit 83; return 1; }
    run_zenity_capture() { [[ $2 == --info ]] || exit 84; printf 'notice\n'; }
    run_progress_dialog
fi
exit 7
'''
        # Refuse each checklist output in turn. Keep the actual selector,
        # dialog capture, worker supervision and EXIT cleanup. The handoff
        # stays outside the session so its removal cannot hide publication.
        tracks = r'''
source ./gui-functions.sh
TEMP_DIR=$1 fault=$2 SCRIPT_DIR=$3 RUNTIME_TMPDIR=$PWD
ARTE_CATALOG_FILE=$TEMP_DIR/catalogue.json ARTE_SELECTION_FILE=$TEMP_DIR.handoff
LOG_FILE=$TEMP_DIR/live.log PGID_FILE=$TEMP_DIR/pgid WORKER_IDENTITY_TOKEN=$TEMP_DIR/identity
exec 3>&1
block_output() {
    local path=$1 kind
    case $path in
        "$TEMP_DIR"/.track-choice.*) kind=choice ;;
        "$TEMP_DIR/arte-rows") kind=rows ;;
        *) exit 80 ;;
    esac
    if [[ $fault != initial ]]; then
        [[ -f $path && ! -L $path ]] && command mv -- "$path" "$TEMP_DIR/previous" || exit 81
    fi
    mkdir -- "$path" || exit 82
    printf 'blocked %s\n' "$kind" >&3
}
mv() {
    local stage=initial
    [[ ! -f $4 ]] || stage=refresh
    command mv "$@" || return 83
    if [[ $4 == "$TEMP_DIR/arte-selection-confirmation.json" ]]; then
        printf '%s\n' "$stage" >&3
        if [[ $fault == "$stage" ]]; then block_output "$TEMP_DIR/arte-rows"; fi
    fi
}
exec_zenity() {
    local stage answer
    if [[ $1 == --error && $3 == '--text=Unable to '* ]]; then
        printf 'error\n' >&3
        return 0
    fi
    [[ $1 == --list && $2 == --checklist ]] || exit 84
    case $4 in
        '--text=Audio tracks:'*) stage=audio answer=ja ;;
        '--text=Subtitles:'*) stage=subtitles answer=fr ;;
        *) exit 85 ;;
    esac
    printf '%s\n' "$answer"
    printf '%s\n' "$stage" >&3
    case $fault in
        "$stage-choice") block_output "$choice_file" ;;
        "$stage-rows") block_output "$TEMP_DIR/arte-rows" ;;
    esac
}
retain_sanitized_log() {
    [[ -z $WORKER_PID && -z $WORKER_PGID && $WAITED_WORKER_STATUS == 143 ]] || exit 86
    printf 'reaped\n' >&3
}
# The worker also exits on loss of its parent if a regression prevents EXIT.
mkfifo -m 600 "$TEMP_DIR/ready"
exec {gate}<>"$TEMP_DIR/ready"
COMMAND=(python3 -I -B -c 'import os, select, sys
parent = os.pidfd_open(int(sys.argv[1]))
os.write(int(sys.argv[2]), b"ready\n")
select.select([parent], [], [], 10)' "$BASHPID" "$gate")
wait_for_fixture_worker() {
    local event
    IFS= read -r -t 5 -u "$gate" event && [[ $event == ready ]] || exit 87
    exec {gate}>&-
}
trap cleanup EXIT
start_download_worker
wait_for_fixture_worker
if [[ $fault == header || $fault == newline ]]; then
    PROGRESS_PIPE=$TEMP_DIR/fifo PROGRESS_DIALOG_ERROR_FILE=$TEMP_DIR/dialog
    mkfifo -m 600 "$PROGRESS_PIPE"
    exec_zenity() { printf 'failed' >&2; return 70; }
    tail() {
        command tail "$@" || exit 89
        # Refuse the next open immediately after the snapshot or its append.
        case $fault:$4 in
            header:"$PROGRESS_DIALOG_ERROR_FILE" | newline:"$TEMP_DIR"/session-diagnostic.*) ;;
            *) return 0 ;;
        esac
        command mv -- "$LOG_FILE" "$TEMP_DIR/saved" && mkdir -- "$LOG_FILE" || exit 90
        printf 'blocked %s\n' "$fault" >&3
    }
    show_error_with_log() {
        [[ $2 == 'The track analysis dialog failed.' && -z $ZENITY_PID ]] || exit 91
        if [[ $fault == header ]]; then
            [[ -f $TEMP_DIR/saved && ! -s $TEMP_DIR/saved ]] || exit 92
        else
            [[ $(cat -- "$TEMP_DIR/saved" && printf '.') == $'\nTrack analysis dialog diagnostic:\nfailed.' ]] || exit 93
        fi
        printf 'error\n' >&3
    }
    wait_for_arte_catalogue
    exit 94
fi
wait_for_arte_catalogue() { :; }
if [[ $fault == stdout || $fault == stderr ]]; then
    mktemp() {
        local directory
        if [[ ${!#} != zenity-capture.XXXXXXXX ]]; then command mktemp "$@"; return; fi
        directory=$(command mktemp "$@") && mkdir -- "$directory/$fault" || exit 95
        printf 'blocked %s\n' "$fault" >&3
        printf '%s\n' "$directory"
    }
    show_zenity_error() {
        [[ $1 == 'The track selection dialog failed.' && $ZENITY_STATUS == 70 &&
            $ZENITY_ERROR == 'Unable to create the temporary Zenity capture files.' ]] || exit 96
        printf 'error\n' >&3
    }
fi
select_arte_tracks
exit 88
'''
        worker = b'Warning: worker shutdown could not be confirmed.\n'
        preserved = b'Warning: preserving active private GUI temporary files because shutdown remains unconfirmed.\n'
        with ExitStack() as stack:
            full = stack.enter_context(open('/dev/full', 'wb', buffering=0))
            reader, writer = os.pipe()
            stack.callback(os.close, writer)
            os.close(reader)
            # A failed log open writes a Bash diagnostic before the selector
            # runs. A broken stderr must still allow the dialog and EXIT.
            session = self.root / 'log-open-broken-pipe'
            session.mkdir(mode=0o700)
            (session / 'url.txt').write_bytes(b'private fixture\n')
            failure = subprocess.run(
                ['bash', '-c', actor, 'gui-cleanup', str(session), 'log-open', 'broken-pipe'],
                cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=writer, timeout=10, check=False,
            )
            self.assertEqual((failure.returncode, failure.stdout), (73, b'log-open\nTERM\n'))
            self.assertNotIn(session, self.root.iterdir())
            catalogue = {
                'version': 1, 'policy': 'ordinary-tracks-v2', 'id': 'a' * 64,
                'audio': [dict(id='ja', language='ja', label='Japanese', role='main', original=True)],
                'subtitles': [dict(id='fr', language='fr', label='French', role='full', forced=False)],
            }
            for fault, events in (
                ('initial', b'initial\n'),
                ('audio-choice', b'initial\naudio\n'),
                ('audio-rows', b'initial\naudio\n'),
                ('refresh', b'initial\naudio\nrefresh\n'),
                ('subtitles-choice', b'initial\naudio\nrefresh\nsubtitles\n'),
                ('subtitles-rows', b'initial\naudio\nrefresh\nsubtitles\n'),
                ('header', b''), ('newline', b''),
                ('stdout', b'initial\n'), ('stderr', b'initial\n'),
            ):
                with self.subTest(fault=fault):
                    session = self.root / fault
                    session.mkdir(mode=0o700)
                    (session / 'url.txt').write_bytes(b'private fixture\n')
                    path = session / 'catalogue.json'
                    path.touch(mode=0o600)
                    path.write_text(json.dumps(catalogue), encoding='utf-8')
                    result = subprocess.run(
                        ['bash', '-c', tracks, 'track-open', session, fault, PROJECT],
                        cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=writer, timeout=15, check=False,
                    )
                    if fault in ('header', 'newline', 'stdout', 'stderr'):
                        status, blocked = 1, f'blocked {fault}\n'.encode()
                    else:
                        status = 73
                        blocked = b'blocked choice\n' if fault.endswith('-choice') else b'blocked rows\n'
                    self.assertEqual((result.returncode, result.stdout), (status, events + blocked + b'error\nreaped\n'))
                    self.assertFalse(list(self.root.glob('zenity-capture.*')))
                    self.assertFalse(os.path.lexists(session.with_suffix('.handoff')))
                    self.assertNotIn(session, self.root.iterdir())
            refused = b'Warning: unable to confirm the state directory for log retention.\n'
            for mode, status, events, warnings in (
                ('state-mode', 7, b'TERM\n', refused),
                ('state-stat', 7, b'TERM\nidentity\n', refused),
                ('empty', 7, b'TERM\n', b''),
                ('stopped', 7, b'TERM\nsnapshot\n', b'Warning: unable to create a private diagnostic snapshot.\n'),
                ('active', 7, b'TERM\nworker\ngui\n',
                 worker + b'Warning: GUI child shutdown could not be confirmed.\n' + preserved),
                ('cancel', 130, b'monitor\nworker\nnotice\nTERM\nworker\n',
                 b'Warning: worker shutdown could not be confirmed after the progress dialog closed.\n'
                 + worker + preserved),
            ):
                for sink, target in (('normal', subprocess.PIPE), ('closed', subprocess.PIPE),
                                     ('full', full), ('broken-pipe', writer)):
                    with self.subTest(mode=mode, sink=sink):
                        session = self.root / f'{mode}-{sink}'
                        session.mkdir(mode=0o700)
                        url = session / 'url.txt'
                        url.write_bytes(b'private fixture\n')
                        with url.open('rb') as original:
                            (session / 'live.log').write_bytes(b'diagnostic\n')
                            result = subprocess.run(
                                ['bash', '-c', actor, 'gui-cleanup', str(session), mode, sink],
                                cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=target, timeout=10, check=False,
                            )
                            present = session in self.root.iterdir()
                            if present:
                                self.assertTrue(os.path.samestat(os.fstat(original.fileno()), url.lstat()))
                                self.assertEqual(original.read(), b'private fixture\n')
                            self.assertEqual((result.returncode, result.stdout, present),
                                             (status, events, mode in ('active', 'cancel')))
                        if sink == 'normal':
                            self.assertEqual(result.stderr, warnings)

        # Fail at specific boundaries of the real retention and append paths.
        # Keep each displaced inode alive so inode reuse cannot hide a swap.
        diagnostic = r'''
source ./gui-functions.sh
STATE_DIR=$PWD/$1
TEMP_DIR=$STATE_DIR/session
LOG_FILE=$TEMP_DIR/live.log
fault=$1
exec 3>&1
if [[ $fault == create ]]; then
    mktemp() {
        [[ $# == 2 && $1 == "--tmpdir=$TEMP_DIR" && $2 == session-diagnostic.XXXXXXXX ]] || exit 81
        printf 'mktemp refused\n' >&2
        printf '%s\n' "$STATE_DIR/foreign"
        return 74
    }
fi
rm() {
    if [[ $# == 3 && $1 == -f && $2 == -- && $3 == "$TEMP_DIR"/session-diagnostic.* ]]; then
        [[ -f $3 ]] || exit 81
        printf 'unlink\n' >&3
        if [[ $fault == append-lf ]]; then
            command rm "$@" || exit 97
            [[ ! -e $3 ]] || exit 98
            return 0
        fi
        return 73
    fi
    command rm "$@"
}
stat() {
    # Exercise the actual trim pipeline without copying two 8 MiB snapshots.
    if [[ $fault == interrupt-trim && ${!#} == "$TEMP_DIR"/log-snapshot.* ]]; then
        [[ $# == 4 && $1 == -c && $2 == %s && $3 == -- ]] || exit 91
        local -a snapshots=("$TEMP_DIR"/log-snapshot.??????)
        [[ ${#snapshots[@]} == 1 && $4 == "${snapshots[0]}" && -f $4 && ! -L $4 ]] || exit 91
        printf 'measure\n' >&3
        printf '%s\n' "$((LOG_MAX_BYTES + 1))"
        return
    fi
    if [[ ${!#} == "$TEMP_DIR"/session-diagnostic.* ]]; then
        case $fault in
            measure) printf 'measure\n' >&3; return 74 ;;
            malformed) printf 'malformed\n' >&3; printf 'unknown\n'; return ;;
            oversize) printf 'oversize\n' >&3; printf '65538\n'; return ;;
        esac
    fi
    command stat "$@"
}
sed() {
    if [[ $fault == interrupt-filter* && $1 == -E ]]; then
        printf 'filter\n' >&3
        if [[ $CLEANUP_DONE == false ]]; then
            kill -TERM "$BASHPID"
            return 74
        fi
        if [[ $fault == interrupt-filter-twice ]]; then return 74; fi
    fi
    if [[ $fault == trim && ${!#} == "$TEMP_DIR"/session-diagnostic.* ]]; then
        printf 'trim\n' >&3
        return 74
    fi
    command sed "$@"
}
tail() {
    local path=$4
    if [[ $fault == interrupt-trim && $path == "$TEMP_DIR"/log-snapshot.* ]]; then
        [[ $# == 4 && $1 == -c && $2 == "$LOG_MAX_BYTES" && $3 == -- ]] || exit 91
        [[ $gui_shell == "$$" && $gui_shell != "$BASHPID" ]] || exit 91
        printf 'trim\n' >&3
        if [[ $CLEANUP_DONE == false ]]; then
            printf 'cut\ndiagnostic https://example.invalid/private\n'
            kill -TERM -- "$gui_shell"
            return 74
        fi
    fi
    if [[ $fault == interrupt-copy && $path == "$LOG_FILE" ]]; then
        printf 'copy\n' >&3
        if [[ $CLEANUP_DONE == false ]]; then
            kill -TERM "$BASHPID"
            return 74
        fi
    fi
    if [[ $path == "$STATE_DIR/input" && $fault == late ]]; then
        # The producer crosses the limit after the caller inspected input.
        printf '%065536d\nKEPT\n' 0 >>"$path" || exit 93
        printf 'late\n' >&3
    elif [[ $path == "$STATE_DIR/input" && ( $fault == create || $fault == copy || $fault == bound ) ]]; then
        printf 'read\n' >&3
        return 74
    fi
    if [[ $fault == nul && $path == "$TEMP_DIR"/log-identity.* ]]; then
        # Keep the byte count but replace the last LF of the footer.
        command head -c -1 -- "$path" || exit 94
        printf '\0' || exit 95
        printf 'nul\n' >&3
        return 0
    fi
    command tail "$@" || exit 82
    case $fault:$path in
        append-lf:"$TEMP_DIR"/session-diagnostic.*)
            # Refuse the final open after the diagnostic bytes have been written.
            command mv -- "$LOG_FILE" "$STATE_DIR/observed" || exit 96
            mkdir -- "$LOG_FILE" || exit 97
            return 0 ;;
        extra:"$TEMP_DIR"/log-final-payload.*)
            printf 'unexpected bytes\n' || exit 90
            printf 'extra\n' >&3
            return 0 ;;
        prefix:"$TEMP_DIR"/log-sanitized.* | open:"$TEMP_DIR"/log-sanitized.* | assembled:"$TEMP_DIR"/log-identity.*)
            set -- "$STATE_DIR"/.download-*.log.part
            [[ $# == 1 && -f $1 ]] || exit 83
            if [[ $fault == prefix ]]; then
                printf 'unfiltered prefix\n' >>"$1" || exit 89
                printf 'prefix\n' >&3
                return 0
            fi
            path=$1 ;;
        *) return 0 ;;
    esac
    replace_observed_log "$path"
}
python3() {
    # Swap only after the actual footer comparison, before revalidation.
    command python3 "$@" || return 1
    [[ $# == 6 && $4 == "$TEMP_DIR"/log-identity-expected.* ]] || return 0
    case $fault:$5 in
        grown:"$STATE_DIR"/download-*.log)
            printf 'late bytes\n' >>"$5" || exit 91
            printf 'grown\n' >&3 ;;
        publish:"$STATE_DIR"/.download-*.log.part | final*:"$STATE_DIR"/download-*.log)
            replace_observed_log "$5" ;;
    esac
}
replace_observed_log() {
    local path=$1
    command mv -- "$path" "$STATE_DIR/displaced" || exit 85
    command mv -- "$STATE_DIR/foreign" "$path" || exit 86
    printf '%s' "$path" >"$STATE_DIR/swapped" || exit 87
    printf 'swap\n' >&3
    [[ $fault != final-failure ]]
}
trap cleanup EXIT
case $fault in
    pattern)
        # A fixed redaction pattern must not depend on a successful printf
        # substitution during EXIT. Exercise the failure before cleanup.
        printf() {
            if [[ $# == 1 && $1 == '\170\150\141\155\163\164\145\162' ]]; then return 23; fi
            builtin printf "$@"
        }
        rc=0
        printf '\170\150\141\155\163\164\145\162' || rc=$?
        [[ $rc == 23 ]] || exit 92 ;;
    interrupt-*)
        # The first command of a pipeline gets its own BASHPID.
        readonly gui_shell=$BASHPID
        trap 'handle_gui_signal 143' TERM
        retain_sanitized_log
        exit 96 ;;
    create | append | append-lf | copy | bound | late | measure | malformed | oversize | trim | exact)
        append_session_diagnostic "$STATE_DIR/input" 'Monitor diagnostic:'
        printf 'dialog\n'
        [[ $fault == append-lf ]] || cp -- "$LOG_FILE" "$STATE_DIR/observed"
        LOG_RETENTION_ATTEMPTED=true ;;
    *)
        retain_sanitized_log_impl
        if [[ $fault == normal ]]; then
            [[ $LOG_RETAINED == true && -f $RETAINED_LOG_FILE ]] || exit 88
        else
            [[ $LOG_RETAINED == false && -z $RETAINED_LOG_FILE ]] || exit 84
        fi ;;
esac
exit 7
'''
        warnings = {
            'open': b'unable to open the diagnostic staging file.',
            'assembled': b'the assembled diagnostic log failed validation.',
            'publish': b'the state directory or log changed before publication.',
            'final': b'the published diagnostic log failed final validation.',
            'final-failure': b'the published diagnostic log failed final validation.',
        }
        sizes = {'prefix': 'open', 'extra': 'assembled', 'nul': 'assembled', 'grown': 'final'}
        bounds = ('measure', 'malformed', 'oversize', 'trim')
        interrupted = {
            'interrupt-copy': (b'copy\n', b'unable to snapshot the diagnostic log.'),
            'interrupt-trim': (b'measure\ntrim\n', b'unable to bound the diagnostic snapshot.'),
            'interrupt-filter': (b'filter\n', b'unable to sanitize the diagnostic log.'),
            'interrupt-filter-twice': (b'filter\n', b'unable to sanitize the diagnostic log.'),
        }
        for fault in ('normal', 'pattern', 'create', 'append', 'append-lf', 'copy', 'bound', 'late', 'exact',
                      *bounds, *sizes, *warnings, *interrupted):
            with self.subTest(fault=fault):
                state = self.root / fault
                session = state / 'session'
                state.mkdir(mode=0o700)
                session.mkdir(mode=0o700)
                (session / 'live.log').write_bytes(b'diagnostic\n')
                if fault in interrupted:
                    payload = b'diagnostic https://example.invalid/private\n'
                    if fault == 'interrupt-trim':
                        payload = b'cut\n' + payload + b'complete\n'
                    (session / 'live.log').write_bytes(payload)
                if fault == 'pattern':
                    (session / 'url.txt').write_bytes(b'private fixture\n')
                    (session / 'live.log').write_bytes(b'diagnostic \170\150\141\155\163\164\145\162\n')
                length = 65537 if fault in ('bound', 'trim') else 65536 if fault == 'exact' else 10
                (state / 'input').write_bytes(b'x' * length)
                foreign = state / 'foreign'
                foreign.write_bytes(b'preserve this content\n')
                original = foreign.lstat()
                result = subprocess.run(
                    ['bash', '-c', diagnostic, 'gui-diagnostic', fault],
                    cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
                    capture_output=True, timeout=10, check=False,
                )
                if fault in interrupted:
                    event, message = interrupted[fault]
                    twice = fault == 'interrupt-filter-twice'
                    self.assertEqual(result.returncode, 143, result.stderr)
                    self.assertEqual(result.stdout, event * 2)
                    warning = b'Warning: ' + message + b'\n'
                    self.assertEqual(result.stderr, warning * (2 if twice else 1))
                    self.assertNotIn(session, state.iterdir())
                    self.assertFalse(list(state.glob('.download-*.log.part')))
                    logs = list(state.glob('download-*.log'))
                    self.assertEqual(len(logs), 0 if twice else 1)
                    if logs:
                        data = logs[0].read_bytes()
                        if fault == 'interrupt-trim':
                            rule = b'=' * 60
                            self.assertEqual(data, b'\n'.join((
                                b'diagnostic [REDACTED_URL]', b'complete', b'', rule,
                                b'Diagnostic log information', rule,
                                b'Log file name: ' + os.fsencode(logs[0].name),
                                b'Log full path: ' + os.fsencode(logs[0]), rule, b'',
                            )))
                        else:
                            self.assertTrue(data.startswith(b'diagnostic [REDACTED_URL]\n'))
                        self.assertNotIn(b'example.invalid', data)
                    continue
                if fault in ('normal', 'pattern'):
                    self.assertEqual(result.returncode, 7, result.stderr)
                    self.assertEqual((result.stdout, result.stderr), (b'', b''))
                    retained, = state.glob('download-*.log')
                    prefix = b'diagnostic [REDACTED_SOURCE]\n' if fault == 'pattern' else b'diagnostic\n'
                    payload = retained.read_bytes()
                    self.assertTrue(payload.startswith(prefix))
                    self.assertNotIn(b'\170\150\141\155\163\164\145\162', payload.lower())
                    self.assertFalse(list(state.glob('.download-*.log.part')))
                elif fault == 'create':
                    self.assertEqual(result.stdout, b'dialog\n')
                    self.assertEqual(result.stderr, b'mktemp refused\nWarning: unable to create a private session diagnostic.\n')
                    self.assertEqual((state / 'observed').read_bytes(), b'diagnostic\n')
                    self.assertTrue(os.path.samestat(original, foreign.lstat()))
                    self.assertEqual(foreign.read_bytes(), b'preserve this content\n')
                elif fault == 'late':
                    self.assertEqual((result.stdout, result.stderr), (b'late\nunlink\ndialog\n', b''))
                    self.assertEqual((state / 'observed').read_bytes(), b'diagnostic\n\nMonitor diagnostic:\nKEPT\n\n')
                elif fault == 'append-lf':
                    self.assertEqual(result.stdout, b'unlink\ndialog\n')
                    self.assertEqual(result.stderr, b'Warning: unable to append a private session diagnostic.\n')
                    self.assertEqual((state / 'observed').read_bytes(), b'diagnostic\n\nMonitor diagnostic:\nxxxxxxxxxx')
                elif fault in ('append', 'exact'):
                    self.assertEqual((result.stdout, result.stderr), (b'unlink\ndialog\n', b''))
                    data = b'x' * (65536 if fault == 'exact' else 10)
                    self.assertEqual((state / 'observed').read_bytes(), b'diagnostic\n\nMonitor diagnostic:\n' + data + b'\n')
                elif fault in ('copy', 'bound', *bounds):
                    action = 'bound' if fault in bounds else 'copy'
                    prefix = f'{fault}\n'.encode() if fault in bounds else b'read\n'
                    self.assertEqual(result.stdout, prefix + b'unlink\ndialog\n')
                    self.assertEqual((state / 'observed').read_bytes(), b'diagnostic\n')
                    self.assertEqual(result.stderr, f'Warning: unable to {action} a private session diagnostic.\n'.encode())
                elif fault in sizes:
                    self.assertEqual(result.stdout, f'{fault}\n'.encode())
                    self.assertEqual(result.stderr, b'Warning: ' + warnings[sizes[fault]] + b'\n')
                    self.assertFalse(list(state.glob('download-*.log')))
                    self.assertFalse(list(state.glob('.download-*.log.part')))
                else:
                    self.assertEqual(result.stdout, b'swap\n')
                    self.assertTrue((state / 'displaced').is_file())
                    names = [path for path in state.iterdir() if path.name.startswith(('.download-', 'download-'))]
                    self.assertEqual(len(names), 1)
                    self.assertTrue(os.path.samestat(original, names[0].lstat()))
                    self.assertEqual(os.fsencode(names[0]), (state / 'swapped').read_bytes())
                    self.assertEqual(names[0].read_bytes(), b'preserve this content\n')
                    self.assertEqual(result.stderr, b'Warning: ' + warnings[fault] + b'\n')
                self.assertEqual(result.returncode, 7, result.stderr)
                self.assertNotIn(session, state.iterdir())

    def test_failed_first_save_still_attempts_the_other_owned_registry(self):
        def snapshot(path):
            info = path.stat()
            return path.read_bytes(), (info.st_dev, info.st_ino, info.st_size,
                                       info.st_mtime_ns, info.st_ctime_ns)

        owner = self.admitted(self.launch(save='primary'))
        registry_identities = {path: (path.stat().st_dev, path.stat().st_ino)
                               for path in self.registries}
        primary = next(path for path in self.checkpoints() if path.is_relative_to(self.registries[0]))
        primary_before = snapshot(primary)
        # A second failure must neither replace the first nor erase its
        # original cause. The collision note proves the other root was tried.
        plan = load_plan_module('checkpoint_save_plan')
        missing = self.root / 'missing-registry'
        args = SimpleNamespace(action='save', state=str(owner['state_path']),
                               registry=[str(missing), str(self.registries[1])])
        before = {path: snapshot(path) for path in self.checkpoints()}
        ambiguous = self.output / 'same-media.mp4.part'
        ambiguous.symlink_to('absent')
        try:
            with self.assertRaises(FileNotFoundError) as caught:
                plan.resource_state(args)
            self.assertEqual(caught.exception.errno, errno.ENOENT)
            self.assertEqual(caught.exception.filename, missing.name)
            self.assertIsNone(caught.exception.__cause__)
            note = 'Further checkpoint failure (DESTINATION_EXISTS).'
            self.assertIn(note, getattr(caught.exception, '__notes__', ()))
            damaged = self.root / 'damaged-registry'
            damaged.mkdir(mode=0o700)
            invalid = plan.resource_registry(damaged, owner['state']) / primary.name
            with invalid.open('xb') as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(b'{')
            invalid_before = snapshot(invalid)
            args.registry[0] = str(damaged)
            with self.assertRaisesRegex(plan.PlanError, 'unable to read valid JSON from resource ownership') as bad:
                plan.resource_state(args)
            self.assertIsInstance(bad.exception.__cause__, json.JSONDecodeError)
            self.assertIs(bad.exception.__context__, bad.exception.__cause__)
            self.assertIn(note, getattr(bad.exception, '__notes__', ()))
            self.assertEqual(snapshot(invalid), invalid_before)
            self.assertEqual(ambiguous.readlink(), Path('absent'))
            self.assertEqual({path: snapshot(path) for path in self.checkpoints()}, before)
        finally:
            ambiguous.unlink()
        # Registry reads precede the shared checkpoint. A later write to
        # the first root must not replace the second root's read failure.
        second = next(path for path in before if path.is_relative_to(self.registries[1]))
        args.registry = [str(root) for root in self.registries]
        original_read = plan.read_json
        read_error = OSError(errno.EIO, 'fixture read failure')

        def fail_second_read(path, label):
            if path == second:
                with mock.patch.object(plan.json, 'load', side_effect=read_error):
                    return original_read(path, label)
            return original_read(path, label)

        with (mock.patch.object(plan, 'read_json', side_effect=fail_second_read),
              mock.patch.object(plan, 'replace_private_json',
                                side_effect=OSError(errno.ENOSPC, 'fixture write failure')) as publish):
            with self.assertRaises(plan.PlanError) as failed:
                plan.resource_state(args)
        self.assertEqual((failed.exception.diagnostic_id, failed.exception.errno_number), ('PRIVATE_STORAGE', errno.EIO))
        self.assertIs(failed.exception.__cause__, read_error)
        self.assertIn(f'Further checkpoint failure (errno {errno.ENOSPC}).', failed.exception.__notes__)
        publish.assert_called_once()
        self.assertEqual(publish.call_args.args[0], primary)
        self.assertEqual({path: snapshot(path) for path in self.checkpoints()}, before)

        # A missing publication takes precedence over a later write failure.
        completed = self.output / owner['state']['final_name']
        missing_media = SimpleNamespace(**vars(args), completed_path=str(completed))
        with (mock.patch.object(plan, 'replace_private_json',
                                side_effect=[OSError(errno.ENOSPC, 'fixture write failure'), None]) as publish,
              self.assertRaisesRegex(plan.PlanError, 'completed media disappeared before checkpoint')):
            plan.resource_state(missing_media)
        first_write, second_write = publish.call_args_list
        self.assertEqual((first_write.args[0], second_write.args[0]), (primary, second))
        self.assertIs(second_write.args[1]['active'], False)
        self.assertIsNone(second_write.args[1]['binding'])

        failed_save = self.helper('resource-state', '--state', str(owner['state_path']), '--action', 'save',
                                  '--registry', str(self.registries[0]), '--registry', str(self.registries[1]),
                                  expected=70, save='primary')
        self.assertEqual(failed_save.stdout, b'')
        self.assertIn(b'Error: [IO_ERROR]', failed_save.stderr)
        self.assertIn(b'(errno=5, code=EIO)', failed_save.stderr)
        self.assertNotIn(b'fixture checkpoint write failed', failed_save.stderr)
        self.assertNotIn(os.fsencode(self.root), failed_save.stderr)
        self.assertEqual(snapshot(primary), primary_before)
        attempts_path = self.root / 'save-attempts.jsonl'
        direct_attempts = [Path(json.loads(line)) for line in attempts_path.read_text().splitlines()]
        checkpoints = self.checkpoints()
        fallback = next(path for path in checkpoints if path.is_relative_to(self.registries[1]))
        self.assertTrue(direct_attempts == [primary, fallback], 'Expected the fallback save after the primary refusal')
        self.assertTrue(set(direct_attempts) == set(checkpoints), 'Unexpected checkpoint after the direct save')
        saved_fallback = snapshot(fallback)
        self.assertFalse(json.loads(saved_fallback[0])['active'])
        # The helper reports failure even though it saved the other registry.
        # Existing engine cleanup preserves its incoming status and warns.
        self.finish(owner, release=True)
        records = self.checkpoints()
        self.assertEqual(len(records), 2)
        for path, row in records.items():
            self.assertEqual(row['active'], path.is_relative_to(self.registries[0]))
            self.assertEqual(row['transaction'], owner['state']['transaction'])
        attempts = [Path(json.loads(line)) for line in attempts_path.read_text().splitlines()]
        self.assertTrue(attempts[:len(direct_attempts)] == direct_attempts, 'Direct save receipts changed')
        cleanup_attempts = attempts[len(direct_attempts):]
        self.assertTrue(set(cleanup_attempts) == {primary}, 'Cleanup must retry only its still-active checkpoint')
        self.assertTrue(set(records) == {primary, fallback}, 'Unexpected checkpoint after cleanup')
        self.assertTrue(snapshot(fallback) == saved_fallback, 'Cleanup modified the passive checkpoint')
        self.assertEqual(snapshot(primary), primary_before)
        self.assertEqual({path: (path.stat().st_dev, path.stat().st_ino)
                          for path in self.registries}, registry_identities)
        self.assertIn('This media may remain reserved in this folder.', owner['diagnostic'].read_text())
        self.assertFalse((self.output / 'same-media.mp4.part').exists())
        self.finish(self.launch(), 75)


if __name__ == '__main__':
    unittest.main()
