#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/run-all-signal-integration.sh
# Purpose     : Verify run-all interruption terminates complete child process groups.
# ==============================================================================

set -Eeuo pipefail
umask 077

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
PROJECT_DIR=$(cd -- "${SCRIPT_DIR}/.." && pwd -P)
readonly SCRIPT_DIR PROJECT_DIR
# shellcheck source-path=SCRIPTDIR
# shellcheck source=lib/test-runner.sh
source "${SCRIPT_DIR}/lib/test-runner.sh"

TEST_ROOT=''
TEST_ROOT_IDENTITY=''
REAL_BASH=$(command -v bash)
REAL_SLEEP=$(command -v sleep)
readonly REAL_BASH REAL_SLEEP

remove_test_root() {
    local state
    local removal_status=0

    [[ -n ${TEST_ROOT} ]] || return 0
    if [[ -z ${TEST_ROOT_IDENTITY} ]]; then
        (printf '%s\n' 'Error: run-all signal fixture cleanup lacks an admitted directory identity.' >&2) || :
        return 70
    fi
    # shellcheck disable=SC2310 # The probe returns Python's status. An unobservable directory cannot be removed.
    state=$(_test_runner_log_state "${TEST_ROOT}" "${TEST_ROOT_IDENTITY}") || return 70
    [[ ${state} != absent ]] || return 0
    if [[ ${state} != "${TEST_ROOT_IDENTITY}" ]]; then
        (printf '%s\n' 'Error: unable to confirm run-all signal fixture identity before removal.' >&2) || :
        return 70
    fi
    rm -rf -- "${TEST_ROOT}" 2>/dev/null || removal_status=$?
    if ((removal_status != 0)); then
        (printf 'Error: unable to remove run-all signal fixture (rm status %d).\n' "${removal_status}" >&2) || :
        return 70
    fi
    # shellcheck disable=SC2310 # The probe's explicit status distinguishes failed observation from absence.
    state=$(_test_runner_log_state "${TEST_ROOT}" "${TEST_ROOT_IDENTITY}") || return 70
    if [[ ${state} != absent ]]; then
        (printf '%s\n' 'Error: run-all signal fixture removal was not confirmed.' >&2) || :
        return 70
    fi
}

cleanup() {
    local status=$?

    trap - EXIT HUP INT TERM
    # shellcheck disable=SC2310 # Each failed release or verification returns its own status to the EXIT trap.
    if ! remove_test_root; then
        ((status != 0)) || status=70
    fi
    exit "${status}"
}

main() {
    local mock_bin identity

    for command_name in bash chmod mktemp python3 rm sleep; do
        command -v "${command_name}" >/dev/null 2>&1 || {
            printf 'Error: required test command is absent: %s\n' \
                "${command_name}" >&2
            return 127
        }
    done

    TEST_ROOT=$(mktemp -d)
    trap cleanup EXIT
    trap 'return 129' HUP
    trap 'return 130' INT
    trap 'return 143' TERM
    # shellcheck disable=SC2310 # Only a successful identity probe can admit this new fixture.
    identity=$(_test_runner_log_state "${TEST_ROOT}" '') || return 70
    [[ -n ${identity} && ${identity} != absent ]] || return 70
    TEST_ROOT_IDENTITY=${identity}

    mock_bin="${TEST_ROOT}/bin"
    mkdir -p -- "${mock_bin}"

    cat >"${mock_bin}/shellcheck" <<'EOF_SHELLCHECK'
#!/usr/bin/env bash
set -euo pipefail
if [[ ${1:-} == --version ]]; then
    printf '%s\n' 'ShellCheck - synthetic run-all signal fixture'
fi
exit 0
EOF_SHELLCHECK
    chmod 0755 -- "${mock_bin}/shellcheck"

    cat >"${mock_bin}/python3" <<'EOF_PYTHON_MOCK'
#!/bin/bash
set -euo pipefail
# The process supervisor remains real; scheduled Python tests are inert.
if [[ ${1:-} == -B && ${2:-} == ./tests/*-integration.py ]]; then
    if [[ ${MOCK_PYTHON_SIGNAL:-0} == 1 &&
        $2 == ./tests/release-docs-integration.py ]]; then
        exec /usr/bin/python3 -c '
import os
from pathlib import Path
import subprocess

child = subprocess.Popen([os.environ["REAL_SLEEP"], "60"])
Path(os.environ["MOCK_IMMEDIATE_MARKER"]).write_text(str(os.getpid()))
Path(os.environ["MOCK_DESCENDANT_MARKER"]).write_text(str(child.pid))
child.wait()
'
    fi
    exit 0
fi
exec /usr/bin/python3 "$@"
EOF_PYTHON_MOCK
    chmod 0755 -- "${mock_bin}/python3"

    cat >"${mock_bin}/bash" <<'EOF_BASH_MOCK'
#!/bin/bash
set -Eeuo pipefail
: "${REAL_BASH:?}"
: "${REAL_SLEEP:?}"

if [[ ${MOCK_IGNORE_SIGNALS:-0} == 1 ]]; then
    trap '' HUP INT TERM
fi

if [[ " $* " == *' ./tests/runtime-manager-integration.sh '* ]]; then
    : "${MOCK_IMMEDIATE_MARKER:?}"
    : "${MOCK_DESCENDANT_MARKER:?}"
    printf '%s\n' "$$" >"${MOCK_IMMEDIATE_MARKER}"
    "${REAL_BASH}" -c '
        marker=$1
        sleep_bin=$2
        ignore_signals=$3
        if [[ ${ignore_signals} == 1 ]]; then
            trap "" HUP INT TERM
        fi
        printf "%s\n" "$$" >"${marker}"
        exec "${sleep_bin}" 60
    ' bash         "${MOCK_DESCENDANT_MARKER}"         "${REAL_SLEEP}"         "${MOCK_IGNORE_SIGNALS:-0}" &
    wait "$!"
fi

exit 0
EOF_BASH_MOCK
    chmod 0755 -- "${mock_bin}/bash"

    env \
        REAL_BASH="${REAL_BASH}" \
        REAL_SLEEP="${REAL_SLEEP}" \
        PROJECT_DIR="${PROJECT_DIR}" \
        TEST_ROOT="${TEST_ROOT}" \
        MOCK_BIN="${mock_bin}" \
        python3 -I -B - <<'PY_CONTROLLER'
import fcntl
import importlib.util
import os
import pathlib
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time

project_dir = pathlib.Path(os.environ["PROJECT_DIR"])
test_root = pathlib.Path(os.environ["TEST_ROOT"])
mock_bin = pathlib.Path(os.environ["MOCK_BIN"])
real_bash = os.environ["REAL_BASH"]
real_sleep = os.environ["REAL_SLEEP"]

# Each HUP scenario observes its own supervisor in a private runner copy.
observer_spec = importlib.util.spec_from_file_location(
    "run_all_hup_observer", project_dir / "tests/lib/run-all-hup-observer.py"
)
if observer_spec is None or observer_spec.loader is None:
    raise AssertionError("Python-HUP diagnostic helper is unavailable")
observer_module = importlib.util.module_from_spec(observer_spec)
sys.modules[observer_spec.name] = observer_module
observer_spec.loader.exec_module(observer_module)
observer_module.check_contract(project_dir, test_root)


def wait_runner(runner: subprocess.Popen[bytes]) -> str:
    """Drain stderr while waiting so diagnostics cannot block cancellation."""
    _, stderr = runner.communicate(timeout=10)
    return (stderr or b"").decode("utf-8", errors="replace")


def report_timeout(runner: subprocess.Popen[bytes], *pids: int) -> None:
    """Record bounded process/pipe state without arguments or environment data."""
    direct_children: list[int] = []
    try:
        with pathlib.Path(f"/proc/{runner.pid}/task/{runner.pid}/children").open("rb") as handle:
            children = handle.read(4096)
        # procfs terminates each PID with a space; omit a truncated final token.
        for child in children.split(b" ")[:-1][:128]:
            if re.fullmatch(rb"[1-9][0-9]{0,9}", child):
                direct_children.append(int(child))
    except OSError:
        pass
    for pid in dict.fromkeys((runner.pid, *pids, *direct_children)):
        if pid <= 0:
            continue
        process = pathlib.Path(f"/proc/{pid}")
        try:
            with (process / "stat").open("rb") as handle:
                value = handle.read(4096).decode("ascii", errors="replace")
            fields = value[value.rfind(") ") + 2:].split()
            if len(fields) < 4 or not all(field.isdigit() for field in fields[1:4]):
                raise ValueError("invalid process identity")
            with (process / "status").open("rb") as handle:
                status = handle.read(16384).decode("ascii", errors="replace")
            signal_fields = []
            for name in ("SigIgn", "SigBlk", "SigPnd", "ShdPnd", "SigCgt"):
                match = re.search(rf"^{name}:\s*([0-9a-fA-F]+)$", status, re.M)
                signal_fields.append(f"{name}={match.group(1) if match else 'unavailable'}")
            with (process / "wchan").open("rb") as handle:
                wchan = handle.read(80).decode("ascii", errors="replace").strip()
            if not re.fullmatch(r"[A-Za-z0-9_+.-]{1,80}", wchan):
                wchan = "unavailable"
            state = fields[0] if re.fullmatch(r"[A-Za-z]", fields[0]) else "?"
            print(
                f"Timeout process: pid={pid} ppid={fields[1]} pgid={fields[2]} "
                f"sid={fields[3]} state={state} wchan={wchan} "
                f"{' '.join(signal_fields)}",
                file=sys.stderr, flush=True,
            )
        except (OSError, ValueError):
            print(f"Timeout process: pid={pid} unavailable", file=sys.stderr, flush=True)
    if runner.stderr is not None:
        try:
            descriptor = runner.stderr.fileno()
            pending = struct.unpack("i", fcntl.ioctl(descriptor, termios.FIONREAD, struct.pack("i", 0)))[0]
            capacity = fcntl.fcntl(descriptor, fcntl.F_GETPIPE_SZ)
            print(f"Timeout stderr pipe: pending={pending} capacity={capacity}", file=sys.stderr, flush=True)
        except (OSError, ValueError):
            print("Timeout stderr pipe: unavailable", file=sys.stderr, flush=True)


import importlib.util

identity_spec = importlib.util.spec_from_file_location(
    "fixture_process_identity", project_dir / "tests/process-observer.py"
)
if identity_spec is None or identity_spec.loader is None:
    raise AssertionError("Independent process observer is unavailable")
identity_observer = importlib.util.module_from_spec(identity_spec)
identity_spec.loader.exec_module(identity_observer)
# Keep a possible cold build out of the marker-to-signal interval.
identity_observer.observer_binary()


def running(pid: int, identity_token) -> bool:
    expected = os.fsencode(f"YTDLP_ARIA2_RUN_ALL_SIGNAL_TOKEN={identity_token}")
    return identity_observer.token_process_is_live(pid, expected)


def wait_marker(path: pathlib.Path, runner: subprocess.Popen[bytes]) -> int:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if path.exists() and path.stat().st_size:
            return int(path.read_text(encoding="ascii").strip())
        if runner.poll() is not None:
            raise AssertionError(
                f"run-all exited before marker {path.name}: {runner.returncode}"
            )
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for marker {path}")


def wait_gone(pid: int, identity_token: str) -> bool:
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        if not running(pid, identity_token):
            return True
        time.sleep(0.05)
    return not running(pid, identity_token)


FATAL_MASK = sum(1 << (number - 1) for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM))


def require_signal_pair(parent: int, child: int, token: str, *, stubborn: bool) -> None:
    """Two marker files alone do not prove that the intended pair is alive."""
    if parent == child or not running(parent, token) or not running(child, token):
        raise AssertionError("signal fixture needs two distinct live marked processes")
    if observer_module.process_identity(child)["ppid"] != parent:
        raise AssertionError("signal fixture descendant does not belong to its marked parent")
    if stubborn:
        for pid in (parent, child):
            ignored = observer_module.process_state(pid).get("signals", {}).get("SigIgn", "")
            if not re.fullmatch(r"[a-fA-F0-9]{1,16}", ignored) or int(ignored, 16) & FATAL_MASK != FATAL_MASK:
                raise AssertionError("repeated-signal fixture did not arm both signal guards")


def wait_signal_guard(runner: subprocess.Popen[bytes]) -> None:
    """Wait until run-all has made its fatal-signal cleanup non-reentrant."""
    status_path = pathlib.Path(f"/proc/{runner.pid}/status")
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if runner.poll() is not None:
            raise AssertionError(
                f"run-all exited before arming its signal guard: {runner.returncode}"
            )
        try:
            status_lines = status_path.read_text(encoding="ascii").splitlines()
        except FileNotFoundError:
            time.sleep(0.01)
            continue
        ignored_line = next(
            (line for line in status_lines if line.startswith("SigIgn:")), ""
        )
        if ignored_line:
            ignored_mask = int(ignored_line.split()[1], 16)
            if ignored_mask & FATAL_MASK == FATAL_MASK:
                return
        time.sleep(0.01)
    report_timeout(runner)
    raise AssertionError("run-all did not arm its fatal-signal guard in time")


def terminate_if_needed(pid: int, identity_token: str) -> None:
    try:
        descriptor = os.pidfd_open(pid)
    except ProcessLookupError:
        return
    try:
        # A numeric PID may be reused during observation. The signal always
        # targets the descriptor opened before checking the fixture marker.
        if running(pid, identity_token):
            try:
                signal.pidfd_send_signal(descriptor, signal.SIGKILL)
            except ProcessLookupError:
                pass
    except BaseException as first:
        try:
            os.close(descriptor)
        except OSError as close_error:
            first.add_note(f"Rescue pidfd close also failed (errno {close_error.errno}).")
        raise
    else:
        os.close(descriptor)


def finish_case(runner, identity_token, *pids, dispatched=True):
    primary = sys.exception()
    first = primary
    unavailable = object()

    def attempt(label, operation, *arguments, **options):
        nonlocal first
        try:
            return operation(*arguments, **options)
        except Exception as error:
            if first is None:
                first = error
            else:
                first.add_note(f"Runner fixture cleanup failed: {label}.")
            return unavailable

    if attempt("runner poll", runner.poll) is None:
        if not dispatched:
            # Invalid markers can omit a child. Let the runner retire its
            # authenticated groups before falling back to individual rescue.
            attempt("runner terminate", runner.terminate)
            attempt("runner drain", runner.communicate, timeout=5)
        if runner.returncode is None:
            attempt("runner kill", runner.kill)
            attempt("runner wait", runner.wait, timeout=5)
    for pid in pids:
        if pid:
            attempt("descendant rescue", terminate_if_needed, pid, identity_token)
    if runner.stderr is not None:
        attempt("stderr close", runner.stderr.close)
    attempt("observer shutdown", identity_observer.close_utilities)
    if primary is None and first is not None:
        raise first


# Establish actual capture backpressure before waiting: a wait-then-read
# controller blocks the signal handler before it can finish normal cleanup.
noise_marker = test_root / "stderr-ready.pid"
noise_size_file = test_root / "stderr-size"
noise_started_file = test_root / "stderr-write-started"
noise_finished_file = test_root / "stderr-write-finished"
noise_write_fd = None
noise_fixture = r'''
set -euo pipefail
source "$1"
size_file=$3
started_file=$4
finished_file=$5
test_runner_initialize
trap test_runner_exit_cleanup EXIT
noise_interrupt() {
    size=$(<"${size_file}")
    printf '%s\n' "${size}" >"${started_file}"
    printf '%*s' "${size}" '' >&2
    printf 'finished\n' >"${finished_file}"
    test_runner_handle_signal INT 130
}
trap noise_interrupt INT
printf '%s\n' "$$" >"$2"
while :; do sleep 0.01; done
'''
noise_runner = subprocess.Popen(
    [real_bash, "-c", noise_fixture, "stderr-fixture",
     str(project_dir / "tests/lib/test-runner.sh"), str(noise_marker), str(noise_size_file),
     str(noise_started_file), str(noise_finished_file)],
    env={**os.environ, "TMPDIR": str(test_root)},
    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
)
try:
    wait_marker(noise_marker, noise_runner)
    if noise_runner.stderr is None:
        raise AssertionError("stderr fixture has no capture pipe")
    capacity = fcntl.fcntl(noise_runner.stderr, fcntl.F_GETPIPE_SZ)
    # Reopen our own capture pipe for write readiness, not a child's procfs FD.
    # This adds no dependency on syscall/ptrace access and changes no FD flags.
    noise_write_fd = os.open(
        f"/proc/self/fd/{noise_runner.stderr.fileno()}", os.O_WRONLY | os.O_CLOEXEC
    )
    read_identity = os.fstat(noise_runner.stderr.fileno())
    write_identity = os.fstat(noise_write_fd)
    if ((read_identity.st_dev, read_identity.st_ino) !=
            (write_identity.st_dev, write_identity.st_ino)):
        raise AssertionError("write-readiness descriptor does not identify the capture pipe")
    writable = select.poll()
    writable.register(noise_write_fd, select.POLLOUT)
    previous_blocked = None
    noise_size_file.write_text(str(capacity * 2), encoding="ascii")
    noise_runner.send_signal(signal.SIGINT)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        pending = struct.unpack(
            "i", fcntl.ioctl(noise_runner.stderr, termios.FIONREAD, struct.pack("i", 0))
        )[0]
        events = writable.poll(0)
        if any(mask & (select.POLLERR | select.POLLHUP | select.POLLNVAL)
               for _, mask in events):
            raise AssertionError("capture pipe write-readiness observation failed")
        try:
            started = noise_started_file.read_text(encoding="ascii")
        except FileNotFoundError:
            started = ""
        # A partial libc padding write can exhaust slots below nominal capacity.
        # No reader has drained the pipe. The only producer has started a load
        # larger than capacity and has not finished it. Require two concordant
        # nonwritable observations within the existing deadline/poll interval.
        if (pending > 0 and not events and started == f"{capacity * 2}\n"
                and not noise_finished_file.exists()):
            current_blocked = (pending, started)
            if current_blocked == previous_blocked:
                break
            previous_blocked = current_blocked
        else:
            previous_blocked = None
        if noise_runner.poll() is not None:
            raise AssertionError("stderr fixture exited before filling its capture pipe")
        time.sleep(0.01)
    else:
        report_timeout(noise_runner)
        raise AssertionError("stderr fixture did not establish capture backpressure")
    # Our extra writer would retain EOF even after the real producer exits.
    os.close(noise_write_fd)
    noise_write_fd = None
    try:
        noise_output = wait_runner(noise_runner)
    except subprocess.TimeoutExpired:
        report_timeout(noise_runner)
        raise AssertionError("stderr capture blocked runner cancellation") from None
    if noise_runner.returncode != 130 or len(noise_output) != capacity * 2:
        raise AssertionError("stderr draining changed signal status or lost diagnostics")
finally:
    if noise_write_fd is not None:
        os.close(noise_write_fd)
    if noise_runner.poll() is None:
        noise_runner.kill()
        noise_runner.wait(timeout=5)
    if noise_runner.stderr is not None:
        noise_runner.stderr.close()


for name, sig, expected, python_suite in (
    ("hup", signal.SIGHUP, 129, False),
    ("int", signal.SIGINT, 130, False),
    ("term", signal.SIGTERM, 143, False),
    ("python-hup", signal.SIGHUP, 129, True),
    ("python-int", signal.SIGINT, 130, True),
    ("python-term", signal.SIGTERM, 143, True),
):
    immediate_marker = test_root / f"{name}-immediate.pid"
    descendant_marker = test_root / f"{name}-descendant.pid"
    identity_token = str(test_root / f"{name}-identity")
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{mock_bin}:/usr/bin:/bin",
            "REAL_BASH": real_bash,
            "REAL_SLEEP": real_sleep,
            # The production runner retains its five-second grace period. This
            # integration needs only enough time to observe signal delivery;
            # one second still exercises the deliberate KILL escalation.
            "YTDLP_ARIA2_TEST_RUNNER_TERMINATION_POLL_ATTEMPTS": "10",
            "MOCK_IMMEDIATE_MARKER": str(immediate_marker),
            "MOCK_DESCENDANT_MARKER": str(descendant_marker),
            "MOCK_IGNORE_SIGNALS": "0",
            "MOCK_PYTHON_SIGNAL": "1" if python_suite else "0",
            "YTDLP_ARIA2_RUN_ALL_SIGNAL_TOKEN": identity_token,
        }
    )

    observer = None
    runner_path = project_dir / "tests/run-all.sh"
    if sig == signal.SIGHUP:
        try:
            observer = observer_module.HupObserver(project_dir, test_root, name)
        except (OSError, ValueError, UnicodeError):
            raise AssertionError(f"{name} diagnostic setup failed") from None
        runner_path = observer.runner_path
        env.update(observer.environment)

    runner = subprocess.Popen(
        [real_bash, str(runner_path), "--jobs", "4"],
        cwd=project_dir,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    immediate_pid = 0
    descendant_pid = 0
    dispatched = False
    if observer is not None:
        observer.mark("created", runner)
    try:
        immediate_pid = wait_marker(immediate_marker, runner)
        descendant_pid = wait_marker(descendant_marker, runner)
        if observer is not None:
            collecting = wait_marker(observer.ready_path, runner)
        require_signal_pair(immediate_pid, descendant_pid, identity_token, stubborn=False)
        if observer is not None:
            observer.mark("ready", runner, immediate_pid, descendant_pid)
            if not observer.collecting(collecting):
                raise AssertionError(f"{name} collection did not identify the marked supervisor")
        os.kill(runner.pid, sig)
        dispatched = True
        if observer is not None:
            observer.mark("hup_sent", runner)
        try:
            stderr = wait_runner(runner)
        except subprocess.TimeoutExpired:
            if observer is not None:
                observer.mark("timeout", runner)
            report_timeout(runner, immediate_pid, descendant_pid)
            raise AssertionError(f"run-all did not terminate for {name}") from None
        if observer is not None:
            observer.mark("wait_finished", runner)

        return_code = runner.returncode
        if return_code != expected:
            raise AssertionError(
                f"run-all {name} returned {return_code}, expected {expected}: {stderr}"
            )
        if not wait_gone(immediate_pid, identity_token):
            raise AssertionError(
                f"run-all {name} left immediate suite process {immediate_pid}"
            )
        if not wait_gone(descendant_pid, identity_token):
            raise AssertionError(
                f"run-all {name} left descendant process {descendant_pid}"
            )
        if observer is not None and not observer.complete():
            raise AssertionError(f"{name} diagnostic is incomplete")
    finally:
        if observer is not None and sys.exc_info()[0] is not None:
            # Diagnostic I/O must not prevent the original authenticated rescue
            # or replace the failure that selected this path.
            try:
                observer.mark("failed", runner)
                observer.report()
            except (OSError, ValueError):
                try:
                    print(f"{name} diagnostic unavailable", file=sys.stderr, flush=True)
                except OSError:
                    pass
        finish_case(runner, identity_token, immediate_pid, descendant_pid, dispatched=dispatched)

# A second fatal signal during the grace period must not interrupt cleanup.
# The synthetic child and descendant ignore TERM/INT so run-all must reach its
# KILL escalation after the second signal arrives.
immediate_marker = test_root / "reentrant-immediate.pid"
descendant_marker = test_root / "reentrant-descendant.pid"
identity_token = str(test_root / "reentrant-identity")
env = os.environ.copy()
env.update(
    {
        "PATH": f"{mock_bin}:/usr/bin:/bin",
        "REAL_BASH": real_bash,
        "REAL_SLEEP": real_sleep,
        "YTDLP_ARIA2_TEST_RUNNER_TERMINATION_POLL_ATTEMPTS": "10",
        "MOCK_IMMEDIATE_MARKER": str(immediate_marker),
        "MOCK_DESCENDANT_MARKER": str(descendant_marker),
        "MOCK_IGNORE_SIGNALS": "1",
        "MOCK_PYTHON_SIGNAL": "0",
        "YTDLP_ARIA2_RUN_ALL_SIGNAL_TOKEN": identity_token,
    }
)

runner = subprocess.Popen(
    [real_bash, str(project_dir / "tests/run-all.sh"), "--jobs", "4"],
    cwd=project_dir,
    env=env,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.PIPE,
)
immediate_pid = 0
descendant_pid = 0
dispatched = False
try:
    immediate_pid = wait_marker(immediate_marker, runner)
    descendant_pid = wait_marker(descendant_marker, runner)
    require_signal_pair(immediate_pid, descendant_pid, identity_token, stubborn=True)
    os.kill(runner.pid, signal.SIGINT)
    dispatched = True
    # Signal emission order is not proof of Bash trap-dispatch order under
    # load. Observe the non-reentrant guard installed by the first handler,
    # then deliver the second signal during the bounded cleanup grace period.
    wait_signal_guard(runner)
    os.kill(runner.pid, signal.SIGTERM)
    try:
        stderr = wait_runner(runner)
    except subprocess.TimeoutExpired:
        report_timeout(runner, immediate_pid, descendant_pid)
        raise AssertionError(
            "run-all did not finish cleanup after repeated signals"
        ) from None

    return_code = runner.returncode
    if return_code != 130:
        raise AssertionError(
            f"run-all repeated-signal cleanup returned {return_code}, "
            f"expected 130: {stderr}"
        )
    if not wait_gone(immediate_pid, identity_token):
        raise AssertionError(
            f"run-all repeated-signal cleanup left immediate process "
            f"{immediate_pid}"
        )
    if not wait_gone(descendant_pid, identity_token):
        raise AssertionError(
            f"run-all repeated-signal cleanup left descendant "
            f"{descendant_pid}"
        )
finally:
    finish_case(runner, identity_token, immediate_pid, descendant_pid, dispatched=dispatched)

# Generic os.execvp OSError handling is defensive hardening. Do not qualify it with an ENOEXEC text fixture: POSIX execvp falls back to a shell interpreter for that case.

print("run-all signal/descendant integration passed.")
PY_CONTROLLER
}

main "$@"
