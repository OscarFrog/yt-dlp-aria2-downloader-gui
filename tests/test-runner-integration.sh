#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/test-runner-integration.sh
# Purpose     : Verify test-runner diagnosis, timing, concurrency, and statuses.
# ==============================================================================

set -euo pipefail
umask 077

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
readonly SCRIPT_DIR

# shellcheck source-path=SCRIPTDIR
# shellcheck source=lib/assert.sh
source "${SCRIPT_DIR}/lib/assert.sh"
# shellcheck source-path=SCRIPTDIR
# shellcheck source=lib/project-files.sh
source "${SCRIPT_DIR}/lib/project-files.sh"
# shellcheck source-path=SCRIPTDIR
# shellcheck source=lib/test-runner.sh
source "${SCRIPT_DIR}/lib/test-runner.sh"

test_first_dispatched_signal() {
    local starting expected

    for starting in true false; do
        assert_status 129 "first dispatched HUP survives nested TERM (startup=${starting})" \
            timeout --signal=KILL 5s bash -s -- "${SCRIPT_DIR}/lib/test-runner.sh" "${starting}" <<'BASH_FIRST_SIGNAL'
set -euT
source "$1"
TEST_RUNNER_STARTING_CHILD=$2
nested_sent=false
at_handler_entry() {
    if [[ ${FUNCNAME[1]:-} == test_runner_handle_signal && ${nested_sent} == false ]]; then
        nested_sent=true
        printf 'first HUP callback entered\n'
        kill -TERM "${BASHPID}"
    fi
}
trap at_handler_entry DEBUG
trap 'test_runner_handle_signal HUP 129' HUP
trap 'printf "nested TERM dispatched\n"; test_runner_handle_signal TERM 143' TERM
kill -HUP "${BASHPID}"
printf 'deferred=%s/%s\n' "${TEST_RUNNER_DEFERRED_SIGNAL}" "${TEST_RUNNER_DEFERRED_STATUS}"
test_runner_finish_start_transition
exit 92
BASH_FIRST_SIGNAL
        expected=$'first HUP callback entered\nnested TERM dispatched'
        if [[ ${starting} == true ]]; then
            expected+=$'\ndeferred=HUP/129'
        fi
        assert_equals "${expected}" "${ASSERT_OUTPUT}" "first callback and nested dispatch (startup=${starting})"
    done
}

test_completion_record_bytes() {
    local receipt="${TEST_RUNNER_LOG_DIR}/completion-record" stamp='unchanged' wire status

    for wire in 0 123 9223372036854775807; do
        printf '%s\n' "${wire}" >"${receipt}"
        test_runner_read_completion "${receipt}" stamp
        assert_equals "${wire}" "${stamp}" 'read the complete decimal timestamp'
    done
    for wire in '123' '123\x00bogus\n' '1\x0023\n' '123\n4\n' '123\r\n' \
        '00008\n' '١٢٣\n' '１２３\n' '9223372036854775808\n' '10000000000000000000\n'; do
        printf '%b' "${wire}" >"${receipt}"
        stamp='unchanged'
        status=0
        # The scheduler will fall back to its independently observed reap time.
        # shellcheck disable=SC2310
        test_runner_read_completion "${receipt}" stamp || status=$?
        assert_equals '70' "${status}" "reject invalid completion record ${wire}"
        assert_equals 'unchanged' "${stamp}" 'invalid completion time is never returned'
    done
}

test_startup_signal_registration_stress() {
    python3 -I -B - "${SCRIPT_DIR}/lib/test-runner.sh" <<'PY_STARTUP_STRESS'
import json
import os
import pathlib
import signal
import subprocess
import tempfile
import time

library = pathlib.Path(__import__("sys").argv[1])
fixture = r'''
set -u
set -T
source "$1"
marker=$2
registration_gate=$3
signal_sent_gate=$4
unregistered_signal_gate=$5
runner_pid=$BASHPID

_test_runner_exec_child() {
    local attempt=0

    printf '%s\n' "$BASHPID" >"${marker}"
    for ((attempt = 0; attempt < 2000; attempt++)); do
        [[ -e ${registration_gate} ]] && break
        sleep 0.001
    done
    [[ -e ${registration_gate} ]] || exit 70
    kill -INT -- "${runner_pid}" || exit 71
    : >"${signal_sent_gate}"
    exec sleep 30
}

# Keep this stress focused on launch registration and make every iteration
# fast. The production termination implementation has separate integration
# coverage for process-group signaling and escalation.
test_runner_terminate_children() {
    local _signal_name=$1
    local slot=''
    local pid=''
    for slot in "${!TEST_RUNNER_CHILD_PIDS[@]}"; do
        pid=${TEST_RUNNER_CHILD_PIDS[${slot}]}
        kill -KILL -- "${pid}" 2>/dev/null || true
        wait "${pid}" 2>/dev/null || true
        unset 'TEST_RUNNER_CHILD_PIDS[slot]'
        unset 'TEST_RUNNER_CHILD_PGIDS[slot]'
        unset 'TEST_RUNNER_CHILD_COMPLETIONS[slot]'
        unset 'TEST_RUNNER_CHILD_TOKENS[slot]'
        unset 'TEST_RUNNER_CHILD_START_TIMES[slot]'
    done
}

startup_debug_gate() {
    local attempt=0

    if [[ ${BASH_COMMAND} == 'child_pid=$!' ]]; then
        : >"${registration_gate}"
        for ((attempt = 0; attempt < 2000; attempt++)); do
            # Bash 5.2 may retain the pending INT until this DEBUG trap
            # returns. Wait for the sender's acknowledgement instead of
            # requiring the nested signal trap to have run already.
            [[ -e ${signal_sent_gate} ]] && return 0
            sleep 0.001 || true
        done
        return 70
    fi
}

startup_signal_handler() {
    # Prove that INT was observed while the child arrays were still incomplete;
    # a later, ordinary signal would not exercise startup deferral.
    if [[ ${TEST_RUNNER_STARTING_CHILD} == true &&
        -z ${TEST_RUNNER_CHILD_PIDS[0]:-} ]]; then
        : >"${unregistered_signal_gate}"
    fi
    test_runner_handle_signal INT 130
}

trap startup_debug_gate DEBUG
trap startup_signal_handler INT
trap 'test_runner_handle_signal TERM 143' TERM
test_runner_initialize
test_runner_start_child 0 '' bash -c 'exit 0'
exit 99
'''


import importlib.util

identity_spec = importlib.util.spec_from_file_location(
    "fixture_process_identity", pathlib.Path(library).parent.parent / "process-observer.py"
)
if identity_spec is None or identity_spec.loader is None:
    raise AssertionError("Independent process observer is unavailable")
identity_observer = importlib.util.module_from_spec(identity_spec)
identity_spec.loader.exec_module(identity_observer)


def running(pid: int, token) -> bool:
    expected = os.fsencode(f"YTDLP_ARIA2_TEST_CHILD_TOKEN={token}")
    return identity_observer.token_process_is_live(pid, expected)


with identity_observer.runner_fixture_directory(tempfile.TemporaryDirectory(prefix="runner-startup-stress-")) as temp_dir:
    root = pathlib.Path(temp_dir)
    for iteration in range(30):
        marker = root / f"child-{iteration}.pid"
        registration_gate = root / f"registration-{iteration}.ready"
        signal_sent_gate = root / f"signal-sent-{iteration}.ready"
        unregistered_signal_gate = root / f"signal-unregistered-{iteration}.ready"
        fixture_env = os.environ.copy()
        fixture_env["YTDLP_ARIA2_TEST_CHILD_TOKEN"] = str(marker)
        process = subprocess.Popen(
            [
                "bash",
                "-c",
                fixture,
                "bash",
                str(library),
                str(marker),
                str(registration_gate),
                str(signal_sent_gate),
                str(unregistered_signal_gate),
            ],
            env=fixture_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        started = time.monotonic_ns()
        try:
            _, stderr = process.communicate(timeout=10)
        except subprocess.TimeoutExpired as error:
            with identity_observer.runner_fixture_cleanup():
                # Record the failure while the original Popen child still pins its
                # private session. Observation precedes rescue and never reaps it.
                observation = {
                    "event": "startup-timeout-before-rescue",
                    "iteration": iteration,
                    "monotonic_start_ns": started,
                    "monotonic_failure_ns": time.monotonic_ns(),
                    "registration_ready": registration_gate.exists(),
                    "sender_acknowledged": signal_sent_gate.exists(),
                    "handler_observed_unregistered": unregistered_signal_gate.exists(),
                    "processes": {},
                }
                try:
                    observed = os.waitid(os.P_PID, process.pid,
                                         os.WEXITED | os.WNOHANG | os.WNOWAIT)
                    observation["parent_waitable"] = (None if observed is None else
                                                     {"code": observed.si_code, "status": observed.si_status})
                except OSError as wait_error:
                    observation["parent_waitable"] = {"unavailable_errno": wait_error.errno}
                pids = [process.pid]
                try:
                    pids.append(int(marker.read_text(encoding="ascii").strip()))
                except (OSError, ValueError):
                    pass
                for pid in pids:
                    details = {}
                    for name in ("stat", "status", "wchan"):
                        try:
                            details[name] = pathlib.Path(f"/proc/{pid}/{name}").read_text()
                        except OSError as read_error:
                            details[name] = {"unavailable_errno": read_error.errno}
                    try:
                        details["stderr_descriptor"] = os.readlink(f"/proc/{pid}/fd/2")
                    except OSError as read_error:
                        details["stderr_descriptor"] = {"unavailable_errno": read_error.errno}
                    observation["processes"][str(pid)] = details
                print(json.dumps(observation, sort_keys=True), flush=True)
            stderr = identity_observer.abort_runner_fixture_session(process) or error.stderr or b""
            raise AssertionError(
                f"startup signal iteration {iteration} timed out: "
                f"{stderr.decode(errors='replace')}"
            ) from error
        except BaseException:
            identity_observer.abort_runner_fixture_session(process)
            raise
        child_pid = 0
        if marker.exists():
            child_pid = int(marker.read_text(encoding="ascii").strip())
        try:
            if process.returncode != 130:
                raise AssertionError(
                    f"startup signal iteration {iteration} returned "
                    f"{process.returncode}, expected first-signal status 130: "
                    f"{stderr.decode(errors='replace')}"
                )
            if not child_pid:
                raise AssertionError(
                    f"startup signal iteration {iteration} published no child PID"
                )
            if not unregistered_signal_gate.exists():
                raise AssertionError(
                    f"startup signal iteration {iteration} was not observed "
                    "before child-array registration"
                )
            if running(child_pid, marker):
                raise AssertionError(
                    f"startup signal iteration {iteration} left child {child_pid}"
                )
        finally:
            with identity_observer.runner_fixture_cleanup():
                if child_pid and running(child_pid, marker):
                    try:
                        os.kill(child_pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
PY_STARTUP_STRESS
}

test_startup_signal_final_transition() {
    python3 -I -B - "${SCRIPT_DIR}/lib/test-runner.sh" <<'PY_FINAL_TRANSITION'
import os
import pathlib
import signal
import subprocess
import tempfile

library = pathlib.Path(__import__("sys").argv[1])
fixture = r'''
set -u
set -T
source "$1"
marker=$2
runner_pid=$BASHPID
final_gate_fired=false

_test_runner_exec_child() {
    printf '%s\n' "$BASHPID" >"${marker}"
    exec sleep 30
}

test_runner_terminate_children() {
    local _signal_name=$1
    local slot=''
    local pid=''
    for slot in "${!TEST_RUNNER_CHILD_PIDS[@]}"; do
        pid=${TEST_RUNNER_CHILD_PIDS[${slot}]}
        kill -KILL -- "${pid}" 2>/dev/null || true
        wait "${pid}" 2>/dev/null || true
        unset 'TEST_RUNNER_CHILD_PIDS[slot]'
        unset 'TEST_RUNNER_CHILD_PGIDS[slot]'
        unset 'TEST_RUNNER_CHILD_COMPLETIONS[slot]'
        unset 'TEST_RUNNER_CHILD_TOKENS[slot]'
        unset 'TEST_RUNNER_CHILD_START_TIMES[slot]'
    done
}

final_transition_gate() {
    local attempt=0

    if [[ ${final_gate_fired} == false &&
        ${BASH_COMMAND} == 'TEST_RUNNER_STARTING_CHILD=false' &&
        -z ${TEST_RUNNER_DEFERRED_SIGNAL} ]]; then
        final_gate_fired=true
        for ((attempt = 0; attempt < 100; attempt++)); do
            [[ -s ${marker} ]] && break
            sleep 0.001
        done
        [[ -s ${marker} ]] || return 70
        kill -TERM -- "${runner_pid}"
    fi
}

trap final_transition_gate DEBUG
trap 'test_runner_handle_signal TERM 143' TERM
test_runner_initialize
test_runner_start_child 0 '' bash -c 'exit 0'
exit 99
'''


import importlib.util

identity_spec = importlib.util.spec_from_file_location(
    "fixture_process_identity", pathlib.Path(library).parent.parent / "process-observer.py"
)
if identity_spec is None or identity_spec.loader is None:
    raise AssertionError("Independent process observer is unavailable")
identity_observer = importlib.util.module_from_spec(identity_spec)
identity_spec.loader.exec_module(identity_observer)


def running(pid: int, token) -> bool:
    expected = os.fsencode(f"YTDLP_ARIA2_TEST_CHILD_TOKEN={token}")
    return identity_observer.token_process_is_live(pid, expected)


with identity_observer.runner_fixture_directory(tempfile.TemporaryDirectory(prefix="runner-final-transition-")) as temp_dir:
    marker = pathlib.Path(temp_dir) / "child.pid"
    fixture_env = os.environ.copy()
    fixture_env["YTDLP_ARIA2_TEST_CHILD_TOKEN"] = str(marker)
    result = subprocess.Popen(
        ["bash", "-c", fixture, "bash", str(library), str(marker)],
        env=fixture_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    child_pid = 0
    try:
        try:
            _, stderr = result.communicate(timeout=5)
        except BaseException:
            identity_observer.abort_runner_fixture_session(result)
            raise
        child_pid = int(marker.read_text(encoding="ascii").strip())
        if result.returncode != 143:
            raise AssertionError(
                "final-transition signal returned "
                f"{result.returncode}, expected 143: "
                f"{stderr.decode(errors='replace')}"
            )
        if running(child_pid, marker):
            raise AssertionError(
                f"final-transition signal left child {child_pid}"
            )
    finally:
        with identity_observer.runner_fixture_cleanup():
            if child_pid and running(child_pid, marker):
                try:
                    os.kill(child_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
PY_FINAL_TRANSITION
}

test_ordinary_exit_descendant_cleanup() {
    python3 -I -B - "${SCRIPT_DIR}/lib/test-runner.sh" <<'PY_ORDINARY_DESCENDANTS'
import ctypes
import os
from pathlib import Path
import runpy
import signal
import sys
import tempfile
import time

libc = ctypes.CDLL(None, use_errno=True)
if libc.prctl(36, 1, 0, 0, 0) != 0:
    raise OSError(ctypes.get_errno(), "unable to adopt runner fixture descendants")
# The supervisor scans all of procfs, whose comm field need not be ASCII.
if libc.prctl(15, "révision".encode(), 0, 0, 0) != 0:
    raise OSError(ctypes.get_errno(), "unable to name the runner fixture controller")
library = sys.argv[1]
runner_process = runpy.run_path(str(Path(library).parents[1] / "process-observer.py"))["isolated_runner_process"]
fixture = r'''
set -euo pipefail
source "$1"
trap 'test_runner_handle_signal TERM 143' TERM
trap test_runner_exit_cleanup EXIT
test_runner_initialize
test_runner_start_child 0 '' python3 -I -B "$2" "$3" "$4" "$5"
status=0
test_runner_wait_child 0 || status=$?
printf 'status=%s slots=%s\n' "${status}" "${#TEST_RUNNER_CHILD_PIDS[@]}"
exit "${status}"
'''
worker = '''import os, signal, sys, time
child = os.fork()
if child:
    while not os.path.exists(sys.argv[1]):
        time.sleep(0.01)
    os._exit(int(sys.argv[2]))
os.close(1)
os.close(2)
os.environ.pop("YTDLP_ARIA2_TEST_RUNNER_CHILD_TOKEN", None)
os.execve(sys.executable, [sys.executable, "-I", "-B", "-c", r"""
import os, signal, sys, time
with open("/proc/self/environ", "rb") as environment:
    if b"YTDLP_ARIA2_TEST_RUNNER_CHILD_TOKEN=" in environment.read():
        raise RuntimeError("fixture descendant still exposes the runner token")
if sys.argv[3] == "resistant":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
with open("/proc/self/stat", "rb") as state:
    start = int(state.read().rsplit(b") ", 1)[1].split()[19])
with open(sys.argv[1] + ".tmp", "w", encoding="ascii") as marker:
    marker.write(f"{os.getpid()} {start}")
os.rename(sys.argv[1] + ".tmp", sys.argv[1])
while True:
    time.sleep(1)
""", *sys.argv[1:]], os.environ)
'''

def snapshot(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        return None
    if fields[0] in {b"Z", b"X"}:
        return None
    return int(fields[19]), int(fields[1]), int(fields[2]), int(fields[3])

with tempfile.TemporaryDirectory(prefix="runner-ordinary-descendants-") as raw:
    root = Path(raw)
    program = root / "worker.py"
    program.write_text(worker, encoding="utf-8")
    for status, behavior, cancel in ((0, "normal", False), (42, "normal", False),
                                     (42, "resistant", False), (0, "resistant", True)):
        marker = root / f"child-{status}-{behavior}-{cancel}"
        environment = dict(os.environ, TMPDIR=raw, YTDLP_ARIA2_TEST_RUNNER_TERMINATION_POLL_ATTEMPTS="5")
        with runner_process(["bash", "-c", fixture, "bash", library, str(program),
                             str(marker), str(status), behavior], env=environment, text=True) as process:
            deadline = time.monotonic() + 5
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            if not marker.exists():
                raise AssertionError("ordinary-exit fixture did not publish its descendant")
            child, start = map(int, marker.read_text(encoding="ascii").split())
            if child <= 0 or start <= 0:
                raise AssertionError("invalid descendant identity")
            if cancel:
                # Adoption by the runner's session leader proves the direct
                # command has exited before we request cancellation.
                while time.monotonic() < deadline:
                    current = snapshot(child)
                    if process.poll() is not None or current is None or current[0] != start:
                        raise AssertionError("lost descendant before adoption")
                    _, parent, group, session = current
                    if parent == group == session:
                        leader = snapshot(parent)
                        if leader and leader[1:] == (process.pid, group, session):
                            break
                    time.sleep(0.005)
                else:
                    raise AssertionError("timed out waiting for descendant adoption")
                process.send_signal(signal.SIGTERM)
            stdout, stderr = process.communicate(timeout=8)
            expected = 143 if cancel else status
            if process.returncode != expected:
                raise AssertionError(f"ordinary exit lost status {expected}: {process.returncode}: {stderr}")
            current = snapshot(child)
            if current and current[0] == start:
                raise AssertionError("runner released a live descendant after its direct command exited")
            if not cancel and stdout != f"status={status} slots=0\n":
                raise AssertionError("runner did not complete ordinary child cleanup before releasing its slot")
PY_ORDINARY_DESCENDANTS
}

# Compare the entire receipt, including its final newline. The shell supplies
# the expected bytes directly so an independent writer cannot fail unobserved.
assert_runner_receipt() {
    (($# == 3)) || test_error 'assert_runner_receipt requires a path, expected text and failure label.'
    local receipt=$1 expected=$2 failure_label=$3 status=0
    { cmp -s -- "${receipt}" - || status=$?; } <<<"${expected}" \
        || test_error 'Cannot supply the expected repeat receipt.'

    case ${status} in
        0) ;;
        1) fail "${failure_label}" ;;
        *) test_error "Cannot compare the repeat receipt (cmp status ${status})." ;;
    esac
}

test_parallel_repeat_runner() {
    local barrier_root="${TEST_RUNNER_LOG_DIR}/repeat-barrier"
    local test_locale label receipt french_decimal
    local line child_order=''

    assert_status 64 'repeat runner rejects an invalid termination grace override' \
        env YTDLP_ARIA2_TEST_RUNNER_TERMINATION_POLL_ATTEMPTS=0 \
        bash "${SCRIPT_DIR}/repeat-qualification.sh" \
        --runs 1 --jobs 1 -- bash -c 'exit 0'

    if french_decimal=$(env LC_ALL=fr_FR.utf8 locale decimal_point 2>/dev/null) && [[ ${french_decimal} == , ]]; then
        receipt="${TEST_RUNNER_LOG_DIR}/rejected-numeric-command"
        assert_status_split 2 'repeat count requires ASCII digits under French collation' \
            env LC_ALL=fr_FR.utf8 bash "${SCRIPT_DIR}/repeat-qualification.sh" --runs '١' -- touch -- "${receipt}"
        assert_text_contains "${ASSERT_STDERR}" 'repetition count must be an integer' 'repeat count admission diagnostic'
        assert_status_split 2 'suite concurrency requires ASCII digits under French collation' \
            env LC_ALL=fr_FR.utf8 bash "${SCRIPT_DIR}/run-all.sh" --jobs '١' --list
        assert_text_contains "${ASSERT_STDERR}" 'test concurrency must be an integer' 'suite concurrency admission diagnostic'
        assert_status_split 64 'termination grace requires ASCII digits under French collation' \
            env LC_ALL=fr_FR.utf8 YTDLP_ARIA2_TEST_RUNNER_TERMINATION_POLL_ATTEMPTS='١' \
            bash "${SCRIPT_DIR}/repeat-qualification.sh" --runs 1 -- touch -- "${receipt}"
        assert_text_contains "${ASSERT_STDERR}" 'termination poll attempts must be an integer' 'grace admission diagnostic'
        [[ ! -e ${receipt} ]] || fail 'The repeat runner launched a worker for a rejected numeric option.'
    else
        printf '%s\n' 'SKIP: French decimal locale unavailable for numeric runner admission.'
    fi

    assert_status 2 'repeat runner rejects run-count overflow before arithmetic' \
        bash "${SCRIPT_DIR}/repeat-qualification.sh" \
        --runs 18446744073709551617 --jobs 1 -- bash -c 'exit 0'
    assert_status 2 'repeat runner rejects job-count overflow before arithmetic' \
        bash "${SCRIPT_DIR}/repeat-qualification.sh" \
        --runs 1 --jobs 18446744073709551617 -- bash -c 'exit 0'
    assert_status 0 'repeat runner preserves leading-zero count support' \
        bash "${SCRIPT_DIR}/repeat-qualification.sh" \
        --runs 0001 --jobs 0001 -- bash -c 'exit 0'

    mkdir -p -- "${barrier_root}"
    printf -v label '%160s' ''
    label=${label// /é}
    for test_locale in C C.UTF-8; do
        receipt="${barrier_root}/locale-${test_locale}"
        # The child records its inherited locale after the runner admits the label.
        # shellcheck disable=SC2016
        assert_status 0 'repeat runner admits 160 Unicode characters' \
            env LC_ALL="${test_locale}" bash "${SCRIPT_DIR}/repeat-qualification.sh" \
            --runs 1 --label "${label}" -- bash -c 'printf "%s\n" "$LC_ALL" >"$1"' bash "${receipt}"
        assert_runner_receipt "${receipt}" "${test_locale}" \
            'The repeat child must inherit its original locale.'
        assert_status_split 2 'repeat runner rejects 161 Unicode characters' \
            env LC_ALL="${test_locale}" bash "${SCRIPT_DIR}/repeat-qualification.sh" \
            --runs 1 --label "${label}é" -- touch -- "${receipt}-invalid"
        assert_text_contains "${ASSERT_STDERR}" 'one non-empty line of at most 160 characters' \
            'repeat runner reports the label limit'
        [[ ! -e ${receipt}-invalid ]] || fail 'The repeat runner launched the rejected label.'
    done
    # The nested Bash child, not this test shell, expands the repeat metadata.
    # shellcheck disable=SC2016
    assert_status_split 17 'parallel repeat runner preserves ordered failures' \
        timeout --signal=TERM --kill-after=1s 5s \
        bash "${SCRIPT_DIR}/repeat-qualification.sh" \
        --label 'Synthetic repeat' --runs 3 --jobs 3 -- \
        bash -c '
            set -euo pipefail
            root=$1
            iteration=${YTDLP_ARIA2_REPEAT_ITERATION:?}
            total=${YTDLP_ARIA2_REPEAT_TOTAL:?}
            : >"${root}/started-${iteration}"
            for _ in {1..200}; do
                if [[ -e ${root}/started-1 &&
                    -e ${root}/started-2 &&
                    -e ${root}/started-3 ]]; then
                    break
                fi
                sleep 0.01
            done
            [[ -e ${root}/started-1 &&
                -e ${root}/started-2 &&
                -e ${root}/started-3 ]]
            printf "child=%s/%s\n" "${iteration}" "${total}"
            [[ ${iteration} != 2 ]] || exit 17
            [[ ${iteration} != 3 ]] || exit 29
        ' bash "${barrier_root}"

    while IFS= read -r line; do
        if [[ ${line} == child=* ]]; then
            child_order+="${line}"$'\n'
        fi
    done <<<"${ASSERT_STDOUT}"
    assert_equals $'child=1/3\nchild=2/3\nchild=3/3\n' "${child_order}" \
        'repeat runner replays each child exactly once in numeric order'
    assert_text_contains "${ASSERT_STDERR}" \
        'Synthetic repeat 2/3: FAIL (status 17,' \
        'repeat runner reports the exact child failure'
    assert_text_contains "${ASSERT_STDERR}" \
        'Synthetic repeat 3/3: FAIL (status 29,' \
        'the later failure is reported without replacing status 17'
}

test_repeat_report_preserves_child_failure() {
    local case_root="${TEST_RUNNER_LOG_DIR}/repeat-report"
    mkdir -p -- "${case_root}/bin" "${case_root}/tmp"
    cat >"${case_root}/bin/cat" <<'EOF_REPEAT_READ'
#!/usr/bin/env bash
if [[ $# == 2 && $1 == -- && $2 == "${TMPDIR}"/tmp.*/repeat-1.log ]]; then
    printf '%s\n' 'first log read refused' >>"${REPEAT_FAULT_RECEIPT}"
    exit 72
fi
exec /usr/bin/cat "$@"
EOF_REPEAT_READ
    chmod 700 -- "${case_root}/bin/cat"
    # The repeat command consumes each worker’s own iteration, inside its shell.
    # shellcheck disable=SC2016
    assert_status_split 29 'a replay failure cannot replace a later child failure' \
        env TMPDIR="${case_root}/tmp" REPEAT_FAULT_RECEIPT="${case_root}/refusal" \
        PATH="${case_root}/bin:${PATH}" bash "${SCRIPT_DIR}/repeat-qualification.sh" \
        --label Probe --runs 2 --jobs 1 -- bash -c \
        'printf "worker-content=%s\n" "${YTDLP_ARIA2_REPEAT_ITERATION}"
         if [[ ${YTDLP_ARIA2_REPEAT_ITERATION} == 2 ]]; then exit 29; fi'
    assert_runner_receipt "${case_root}/refusal" 'first log read refused' \
        'The first repeat log must be refused exactly once.'
    assert_text_contains "${ASSERT_STDOUT}" 'worker-content=2' 'the second repeat log is replayed'
    assert_text_contains "${ASSERT_STDERR}" 'Probe 2/2: FAIL (status 29,' 'the second child failure is reported'
    assert_text_contains "${ASSERT_STDERR}" 'replay 72' 'the distinct replay failure is reported'
}

test_repeat_clock_preserves_child_failure() {
    local case_root="${TEST_RUNNER_LOG_DIR}/repeat-clock"
    local fixture="${case_root}/fixture/tests"
    mkdir -p -- "${fixture}/lib" "${case_root}/tmp"
    cp -- "${SCRIPT_DIR}/repeat-qualification.sh" "${fixture}/"
    cp -- "${SCRIPT_DIR}/lib/test-runner.sh" "${fixture}/lib/"
    cat >>"${fixture}/lib/test-runner.sh" <<'EOF_REPEAT_CLOCK'
test_runner_read_completion() {
    [[ $# == 2 && -s $1 ]] || return 74
    printf 'receipt %s\n' "${1##*/}" >>"${CLOCK_RECEIPT}"
    : >"${CLOCK_RECEIPT}.pending"
    return 70
}

test_runner_now_ms() {
    if [[ -f ${CLOCK_RECEIPT}.pending ]]; then
        rm -- "${CLOCK_RECEIPT}.pending" || return 75
        printf '%s\n' 'fallback refused' >>"${CLOCK_RECEIPT}"
        return 73
    fi
    printf '%s\n' 1000
}
EOF_REPEAT_CLOCK
    # The payload reads its own iteration inside the child.
    # shellcheck disable=SC2016
    assert_status_split 37 'a clock failure preserves the reaped child and later iterations' \
        env TMPDIR="${case_root}/tmp" CLOCK_RECEIPT="${case_root}/receipt" \
        bash "${fixture}/repeat-qualification.sh" --label Clock --runs 2 --jobs 1 -- bash -c \
        'printf "worker-content=%s\n" "${YTDLP_ARIA2_REPEAT_ITERATION}"
         if [[ ${YTDLP_ARIA2_REPEAT_ITERATION} == 1 ]]; then exit 37; fi'
    assert_runner_receipt "${case_root}/receipt" \
        $'receipt repeat-1.completed\nfallback refused\nreceipt repeat-2.completed\nfallback refused' \
        'Both published completion files must reach the injected fallback.'
    assert_text_contains "${ASSERT_STDOUT}" 'worker-content=1' 'first worker log is replayed'
    assert_text_contains "${ASSERT_STDOUT}" 'worker-content=2' 'second worker log is replayed'
    assert_text_contains "${ASSERT_STDERR}" 'Clock 1/2: FAIL (status 37, unavailable)' 'first child status survives'
    assert_text_contains "${ASSERT_STDOUT}" 'Clock 2/2: PASS (unavailable)' 'later passing child is reported'
    assert_text_contains "${ASSERT_STDERR}" 'duration 73' 'secondary clock failure is reported'
}

test_ffmpeg_cancellation_group_registration() {
    python3 -I -B - "${SCRIPT_DIR}/ffmpeg-generation-compatibility.sh" <<'PY_FFMPEG_GROUP'
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile

source = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
entrypoint = 'main "$@"\n'
if not source.endswith(entrypoint):
    raise AssertionError("FFmpeg qualification entrypoint changed")
fixture = r'''
source "$1"
TEST_ROOT=$2
trap cleanup EXIT
trap 'exit 143' TERM
REAL_SETSID=$3
GATE="$4/parent-group-observed"
REAPED="$4/reaped"

# Fixture generation is irrelevant to group ownership; the actual session
# launches a bounded external process through the real setsid executable.
ffmpeg() { :; }
setsid() {
    for _ in {1..200}; do
        if [[ -e ${GATE} ]]; then
            exec "${REAL_SETSID}" "$@"
        fi
        sleep 0.01
    done
    exit 71
}
ps() {
    # Publish the first real PGID observation before allowing setsid to run.
    local pgid=''
    if [[ -e ${GATE} ]]; then
        # Avoid racing TERM against the mock executable's first instruction.
        for _ in {1..100}; do
            [[ ! -s ${FFMPEG_LAUNCHED} ]] || break
            sleep 0.01
        done
    fi
    pgid=$(command ps "$@") || return
    if [[ ! -e ${GATE} ]]; then
        [[ ${pgid} =~ ^[[:space:]]*([1-9][0-9]*)$ && ${BASH_REMATCH[1]} == "$$" ]] || return 70
        printf '%s\n' "${FFMPEG_PID}" >"${GATE}" || return 70
    fi
    printf '%s\n' "${pgid}"
}
wait() {
    local status=0
    builtin wait "$@" || status=$?
    printf '%s %s\n' "$1" "${status}" >>"${REAPED}" || return 70
    return "${status}"
}
qualify_ffmpeg_cancellation
[[ -s ${REAPED} ]] || fail_test 'missing FFmpeg wait receipt'
printf 'qualified safely\n'
'''
with tempfile.TemporaryDirectory(prefix="ffmpeg-group-regression-") as directory:
    root = pathlib.Path(directory)
    functions = root / "functions.sh"
    functions.write_text(source[:-len(entrypoint)], encoding="utf-8")
    mock_bin = root / "bin"
    mock_bin.mkdir()
    mock_ffmpeg = mock_bin / "ffmpeg"
    mock_ffmpeg.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$$" >"$FFMPEG_LAUNCHED" || exit 70\nexec sleep 2\n',
        encoding="ascii",
    )
    mock_ffmpeg.chmod(0o700)
    case = root / "case"
    case.mkdir()
    launched = root / "launched"
    environment = dict(os.environ, FFMPEG_LAUNCHED=str(launched),
                       PATH=f"{mock_bin}:{os.environ['PATH']}")
    process = subprocess.Popen(
        ["bash", "-c", fixture, "bash", str(functions), str(case),
         shutil.which("setsid"), str(root)],
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=10)
        if process.returncode != 0 or stdout != b"qualified safely\n":
            raise AssertionError(
                f"FFmpeg group qualification failed: {process.returncode}; "
                + stderr.decode(errors="replace")
            )
        gate = (root / "parent-group-observed").read_bytes()
        pid = int(gate)
        if (pid <= 0 or pid == process.pid or gate != f"{pid}\n".encode("ascii")
                or launched.read_bytes() != gate
                or (root / "reaped").read_bytes() != f"{pid} 143\n".encode("ascii")
                or case.exists()):
            raise AssertionError("FFmpeg group launch, termination or cleanup was not confirmed")
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=5)
        if process.stdout is not None:
            process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()
PY_FFMPEG_GROUP
}

test_retained_scheduler_slots() {
    local fixture="${TEST_RUNNER_LOG_DIR}/retained/tests"
    local driver body entry="main \"\$@\"" scheduler outcome expected trace
    local -a retained=()
    # A failed poll never returns a slot. Its exact status remains authoritative.
    assert_status_split 127 'poll failure after a confirmed child failure' \
        timeout --signal=KILL 5s bash -s -- "${SCRIPT_DIR}/lib/test-runner.sh" <<'BASH_SLOT_POLL'
set -eu
source "$1"
TEST_RUNNER_CHILD_PIDS[0]=$BASHPID
test_runner_slot_has_identity() { [[ $1 == 0 ]]; }
sleep() {
    [[ $# == 1 && $1 == 0.01 ]] || exit 98
    printf 'poll\n' >&2
    return 127
}
confirmed=([1]=23)
completed_slot=''
status=0
test_runner_collect_slot completed_slot status confirmed
BASH_SLOT_POLL
    assert_equals poll "${ASSERT_STDERR}" 'missing or repeated scheduler poll'

    mkdir -p -- "${fixture}/lib"
    cp -- "${SCRIPT_DIR}/lib/project-files.sh" "${SCRIPT_DIR}/lib/test-runner.sh" "${fixture}/lib/"
    for driver in run-all.sh repeat-qualification.sh; do
        body=$(<"${SCRIPT_DIR}/${driver}")
        [[ ${body} == *$'\n'"${entry}" ]] || fail "Unexpected entry point in ${driver}"
        printf '%s\n' "${body%"${entry}"}" >"${fixture}/${driver}"
    done

    for scheduler in run_static_validations run_integration_suites run_repetitions; do
        driver=run-all.sh
        [[ ${scheduler} != run_repetitions ]] || driver=repeat-qualification.sh
        for outcome in 0 17 prior; do
            case ${outcome} in
                0) expected=70 ;;
                17) expected=17 ;;
                prior) expected=23 ;;
                *) test_error 'Unknown retained-slot fixture.' ;;
            esac
            assert_status_split "${expected}" "${scheduler} keeps an unconfirmed slot (wait ${outcome})" \
                timeout --signal=KILL 5s bash -s -- "${fixture}/${driver}" "${scheduler}" "${outcome}" <<'BASH_RETAINED'
source "$1"
export TMPDIR="${1%/*}"
paths="$TMPDIR/$2-$3"
JOBS=1
outcome=$3
prior=false
if [[ $outcome == prior ]]; then
    prior=true
    outcome=23
fi
case $2 in
    run_static_validations) declare -n slots=STATIC_VALIDATION_SLOT_INDEX ;;
    run_integration_suites) declare -n slots=INTEGRATION_SLOT_SUITE_INDEX ;;
    run_repetitions) declare -n slots=SLOT_ITERATIONS ;;
esac
test_runner_start_timed_child() {
    [[ $1 == 0 && -z ${TEST_RUNNER_CHILD_PIDS[0]+x} ]] || exit 91
    registered=${slots[0]}
    (exit "$outcome") &
    child=$!
    TEST_RUNNER_CHILD_PIDS[0]=$child
    TEST_RUNNER_CHILD_COMPLETIONS[0]=$3
    printf 'worker\n' >"$2" || exit 92
    printf '1\n' >"$3" || exit 92
    printf '%s\0%s\0' "$2" "$3" >"$paths" || exit 92
}
# Observe the real wait, then refuse the group proof after collection.
wait() {
    [[ $# == 1 && $1 == "$child" ]] || exit 95
    local status=0
    builtin wait "$1" || status=$?
    printf 'wait=%s\n' "$status" >&2
    return "$status"
}
test_runner_group_is_quiescent() {
    [[ $1 == "$child" && $2 == false ]] || exit 96
    if [[ $prior == true ]]; then
        printf 'confirmed\n' >&2
        return 0
    fi
    printf 'unconfirmed\n' >&2
    return 1
}
test_runner_read_completion() {
    [[ $prior == true ]] || exit 93
    prior=false
    outcome=0
    printf -v "$2" '%s' 1
}
test_runner_terminate_children() {
    [[ ${slots[0]} == "$registered" && -s ${TEST_RUNNER_CHILD_COMPLETIONS[0]} ]] || exit 94
    [[ ${TEST_RUNNER_CHILD_PIDS[0]} == "$child" ]] || exit 97
    printf 'cleanup=%s/retained\n' "$1" >&2
}
test_runner_initialize
trap test_runner_exit_cleanup EXIT
# A conditional caller disables errexit throughout the schedule.
observed=0
"$2" || observed=$?
printf 'returned=%s\n' "$observed" >&2
exit "$observed"
BASH_RETAINED
            if [[ ${outcome} == prior ]]; then
                trace=$'wait=23\nconfirmed\nwait=0\nunconfirmed\nreturned=23\ncleanup=TERM/retained\n'
            else
                printf -v trace 'wait=%s\nunconfirmed\nreturned=%s\ncleanup=TERM/retained\n' "${outcome}" "${expected}"
            fi
            trace+='Warning: preserving runner logs while child-group shutdown remains unconfirmed.'
            assert_equals "${trace}" "${ASSERT_STDERR}" "${scheduler} preserves the original slot through EXIT"
            if [[ ${outcome} != prior || ${scheduler} == run_repetitions ]]; then
                assert_text_not_contains "${ASSERT_STDOUT}" 'event=complete' 'an unconfirmed group cannot complete'
            else
                [[ ${ASSERT_STDOUT} == *'event=complete '*' status=23'* &&
                    ${ASSERT_STDOUT} != *'event=complete '*'event=complete '* ]] \
                    || fail 'Only the confirmed failure can be reported complete.'
            fi
            mapfile -d '' -t retained <"${fixture}/${scheduler}-${outcome}"
            assert_runner_receipt "${retained[0]}" worker 'EXIT lost the retained log.'
            assert_runner_receipt "${retained[1]}" 1 'EXIT lost the retained completion record.'
        done
    done
}

test_recycled_child_identity_guard() {
    local runner_library="${SCRIPT_DIR}/lib/test-runner.sh"
    local sleep_path=''

    sleep_path=$(command -v -- sleep) \
        || fail 'recycled-child guard could not resolve sleep'
    python3 -I -B - "${runner_library}" "${sleep_path}" <<'PY_RECYCLED_CHILD'
import os
import signal
import subprocess
import sys

library, sleep_path = sys.argv[1:]
decoy = subprocess.Popen([sleep_path, "30"], start_new_session=True)
fixture = r'''
set -euo pipefail
source "$1"
decoy_pid=$2

# Model a completed child slot whose numeric PID and PGID have since been
# recycled by an unrelated process without the registered identities.
set_decoy_slot() {
    TEST_RUNNER_CHILD_PIDS[0]=${decoy_pid}
    TEST_RUNNER_CHILD_PGIDS[0]=${decoy_pid}
    TEST_RUNNER_CHILD_COMPLETIONS[0]=''
    TEST_RUNNER_CHILD_TOKENS[0]='expected-original-child-token'
    TEST_RUNNER_CHILD_START_TIMES[0]=1
}

set_decoy_slot
status=0
test_runner_wait_any completed_slot 2>/dev/null || status=$?
[[ ${completed_slot} == 0 ]]
((status != 0))
[[ ${#TEST_RUNNER_CHILD_PIDS[@]} == 1 ]]

set_decoy_slot
TEST_RUNNER_TERMINATION_POLL_ATTEMPTS=1

test_runner_terminate_children TERM
# An unrelated live group is not signaling authority or proof of quiescence.
# Retain the observation-only slot rather than authorize scratch cleanup.
[[ ${#TEST_RUNNER_CHILD_PIDS[@]} == 1 ]]
[[ ${#TEST_RUNNER_CHILD_PGIDS[@]} == 1 ]]
[[ ${#TEST_RUNNER_CHILD_COMPLETIONS[@]} == 1 ]]
[[ ${#TEST_RUNNER_CHILD_TOKENS[@]} == 1 ]]
[[ ${#TEST_RUNNER_CHILD_START_TIMES[@]} == 1 ]]
'''

try:
    result = subprocess.run(
        ["bash", "-c", fixture, "bash", library, str(decoy.pid)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=5,
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(
            "recycled-child fixture failed: "
            + result.stderr.decode(errors="replace")
        )
    if decoy.poll() is not None:
        raise AssertionError(
            "test runner signaled a process that did not match the retained "
            "child identity"
        )
finally:
    if decoy.poll() is None:
        try:
            os.killpg(decoy.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    decoy.wait(timeout=5)
PY_RECYCLED_CHILD
}

test_delayed_child_identity_handshake() {
    local runner_library="${SCRIPT_DIR}/lib/test-runner.sh"

    if ! bash -s -- "${runner_library}" <<'BASH_DELAYED_IDENTITY'
set -euo pipefail
source "$1"

# The input is a function definition produced by this trusted shell itself;
# rename only its declaration so the fixture can insert a deterministic delay.
eval "$(
    declare -f test_runner_read_start_time \
        | sed '1s/^test_runner_read_start_time /_test_runner_original_read_start_time /'
)"
test_runner_read_start_time() {
    sleep 0.35
    _test_runner_original_read_start_time "$@"
}

trap test_runner_exit_cleanup EXIT
test_runner_initialize
test_runner_start_child 0 '' bash -c 'exit 0'
[[ ${TEST_RUNNER_CHILD_START_TIMES[0]:-} =~ ^[1-9][0-9]*$ ]]

shopt -s nullglob
identity_files=("${TEST_RUNNER_LOG_DIR}"/child-*.identity)
shopt -u nullglob
((${#identity_files[@]} == 0))

test_runner_wait_child 0
test_runner_cleanup
trap - EXIT
BASH_DELAYED_IDENTITY
    then
        fail 'runner accepted or leaked a delayed child identity handshake'
    fi
}

test_child_identity_record_bytes() {
    local receipt="${TEST_RUNNER_LOG_DIR}/identity-record" stamp='unchanged' wire status expected_status

    printf '123 456\n' >"${receipt}"
    test_runner_read_child_identity stamp "${receipt}" 123
    assert_equals '456' "${stamp}" 'read the start time published for the expected PID'
    for wire in '123 456' '124 456\n' '123 456\nother\n' '1\x0023 456\n' \
        '123 456\x00\n' '123  456\n' '123 456 \n' '123 456\r\n' '123 ١٢٣\n' '123 １２３\n'; do
        printf '%b' "${wire}" >"${receipt}"
        stamp='unchanged'
        status=0
        expected_status=70
        [[ ${wire} != '123 456' ]] || expected_status=1
        # Only the incomplete publication is eligible for another read.
        # shellcheck disable=SC2310
        test_runner_read_child_identity stamp "${receipt}" 123 || status=$?
        assert_equals "${expected_status}" "${status}" "reject invalid launcher record ${wire}"
        assert_equals 'unchanged' "${stamp}" 'unauthenticated identity is never returned'
    done

    printf '123 456\n' >"${receipt}"
    chmod 000 -- "${receipt}"
    if [[ -r ${receipt} ]]; then
        printf '%s\n' 'SKIP: current credentials can read mode-000 launcher receipts.'
    else
        stamp='unchanged'
        status=0
        # A complete, inaccessible record cannot justify polling for more bytes.
        # shellcheck disable=SC2310
        test_runner_read_child_identity stamp "${receipt}" 123 2>/dev/null || status=$?
        assert_equals '70' "${status}" 'launcher identity open failed permanently'
        assert_equals 'unchanged' "${stamp}" 'failed open cannot change the caller identity'
    fi
    chmod 600 -- "${receipt}"
}

test_partial_child_identity_handshake() {
    local runner_library="${SCRIPT_DIR}/lib/test-runner.sh"

    if ! bash -s -- "${runner_library}" <<'BASH_PARTIAL_IDENTITY'
set -euo pipefail
source "$1"

# Rename only the trusted reader declaration to observe both actual reads.
eval "$(
    declare -f test_runner_read_child_identity \
        | sed '1s/^test_runner_read_child_identity /_test_runner_original_read_child_identity /'
)"

identity_read_attempts=0
expected_start=''
test_runner_read_child_identity() {
    local partial=''
    local status=0
    identity_read_attempts=$((identity_read_attempts + 1))
    if ((identity_read_attempts == 1)); then
        for _ in {1..300}; do
            [[ -s $2 ]] && break
            sleep 0.01 || return 70
        done
        [[ -s $2 ]] || return 70
        if IFS= read -r partial <"$2"; then
            return 70
        fi
        [[ ${partial} == "$3 " ]] || return 70
        test_runner_read_start_time expected_start "$3" || return 70
        _test_runner_original_read_child_identity "$@" || status=$?
        ((status == 1)) || return 70
        # Release the publisher only after a real incomplete read. The
        # launcher must be gone when the runner decides whether to retry.
        : >"$2.seen" || return 70
        for _ in {1..300}; do
            [[ -e /proc/$3/stat ]] || return 1
            sleep 0.01 || return 70
        done
        return 70
    fi
    _test_runner_original_read_child_identity "$@"
}

_test_runner_launch_child() {
    local child_token=$1
    local identity_file=$2
    local launcher_pid=${BASHPID}
    local launcher_start_time=''
    shift 2

    export YTDLP_ARIA2_TEST_RUNNER_CHILD_TOKEN=${child_token}
    test_runner_read_start_time launcher_start_time "${launcher_pid}" \
        || return 70
    printf '%s ' "${launcher_pid}" >"${identity_file}" || return 70
    for _ in {1..300}; do
        if [[ -e ${identity_file}.seen ]]; then
            printf '%s\n' "${launcher_start_time}" >>"${identity_file}" || return 70
            return 0
        fi
        sleep 0.01 || return 70
    done
    return 70
}

trap test_runner_exit_cleanup EXIT
test_runner_initialize
test_runner_start_child 0 '' bash -c 'exit 0'
((identity_read_attempts == 2))
[[ ${expected_start} =~ ^[1-9][0-9]*$ &&
    ${TEST_RUNNER_CHILD_START_TIMES[0]:-} == "${expected_start}" ]]
test_runner_wait_child 0
test_runner_cleanup
trap - EXIT
BASH_PARTIAL_IDENTITY
    then
        fail 'runner lost a child identity after observing a partial handoff'
    fi
}

test_pre_identity_stopped_launcher_signal() {
    python3 -I -B - "${SCRIPT_DIR}/lib/test-runner.sh" <<'PY_STOPPED_IDENTITY'
import os
import pathlib
import signal
import subprocess
import tempfile
import time

library = pathlib.Path(__import__("sys").argv[1])
fixture = r'''
set -u
source "$1"
marker=$2

_test_runner_launch_child() {
    printf '%s\n' "$BASHPID" >"${marker}"
    kill -STOP -- "$BASHPID"
    return 70
}

trap 'test_runner_handle_signal TERM 143' TERM
TEST_RUNNER_TERMINATION_POLL_ATTEMPTS=2
test_runner_initialize
test_runner_start_child 0 '' bash -c 'exit 0'
exit 99
'''


import importlib.util

identity_spec = importlib.util.spec_from_file_location(
    "fixture_process_identity", pathlib.Path(library).parent.parent / "process-observer.py"
)
if identity_spec is None or identity_spec.loader is None:
    raise AssertionError("Independent process observer is unavailable")
identity_observer = importlib.util.module_from_spec(identity_spec)
identity_spec.loader.exec_module(identity_observer)


def running(pid: int, identity_token) -> bool:
    expected = os.fsencode(f"YTDLP_ARIA2_STOPPED_IDENTITY_TOKEN={identity_token}")
    return identity_observer.token_process_is_live(pid, expected)


with identity_observer.runner_fixture_directory(tempfile.TemporaryDirectory(prefix="runner-stopped-identity-")) as temp_dir:
    root = pathlib.Path(temp_dir)
    marker = root / "launcher.pid"
    identity_token = str(root / "identity")
    # Initialize the native observer outside the launcher's three-second bound.
    if not identity_observer.current_process(os.getpid()):
        raise AssertionError("stopped launcher observer unavailable")
    environment = dict(os.environ, TMPDIR=temp_dir)
    environment["YTDLP_ARIA2_STOPPED_IDENTITY_TOKEN"] = identity_token
    runner = subprocess.Popen(
        ["bash", "-c", fixture, "bash", str(library), str(marker)],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    child_pid = 0
    try:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if runner.poll() is not None:
                raise AssertionError("runner exited before its launcher was observed stopped")
            if not child_pid and marker.exists() and marker.stat().st_size:
                candidate = int(marker.read_bytes())
                if candidate <= 0 or candidate == runner.pid:
                    raise AssertionError("invalid launcher PID")
                child_pid = candidate
            if child_pid:
                first = identity_observer.current_process(child_pid)
                if first and first["state"] == "T" and first["parent"] == runner.pid:
                    if (first["start"] <= 0 or not running(child_pid, identity_token)
                            or identity_observer.current_process(child_pid) != first):
                        raise AssertionError("stopped launcher identity changed")
                    break
            time.sleep(0.01)
        else:
            raise AssertionError("direct launcher was not observed stopped before TERM")

        runner.send_signal(signal.SIGTERM)
        _, stderr = runner.communicate(timeout=5)
        if runner.returncode != 143:
            raise AssertionError(
                f"runner returned {runner.returncode}, expected 143: "
                + stderr.decode(errors="replace")
            )
        if running(child_pid, identity_token):
            raise AssertionError(
                "runner left a launcher stopped before identity publication"
            )
    finally:
        try:
            with identity_observer.runner_fixture_cleanup():
                if runner.poll() is None:
                    runner.kill()
                    runner.wait(timeout=5)
        finally:
            with identity_observer.runner_fixture_cleanup():
                if child_pid and running(child_pid, identity_token):
                    try:
                        os.kill(child_pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
PY_STOPPED_IDENTITY
}

test_signal_resistant_sanitized_child() {
    local runner_library="${SCRIPT_DIR}/lib/test-runner.sh"
    local sleep_path=''

    sleep_path=$(command -v -- sleep) \
        || fail 'signal-resistant fixture could not resolve sleep'
    python3 -I -B - "${runner_library}" "${sleep_path}" <<'PY_SIGNAL_RESISTANT'
import os
import pathlib
import re
import signal
import subprocess
import sys
import tempfile
import time

library, sleep_path = sys.argv[1:]
fixture = r'''
set -euo pipefail
source "$1"
marker=$2
sleep_path=$3

trap test_runner_exit_cleanup EXIT
test_runner_initialize
TEST_RUNNER_TERMINATION_POLL_ATTEMPTS=2
test_runner_start_child 0 '' \
    env -u YTDLP_ARIA2_TEST_RUNNER_CHILD_TOKEN \
    bash -c \
    'trap "" HUP INT TERM; printf "%s\n" "$BASHPID" >"$1"; exec "$2" 30' \
    bash "${marker}" "${sleep_path}"

[[ ${TEST_RUNNER_CHILD_START_TIMES[0]:-} =~ ^[1-9][0-9]*$ ]]
for _ in {1..200}; do
    [[ -s ${marker} ]] && break
    sleep 0.001
done
[[ -s ${marker} ]]

test_runner_terminate_children TERM
[[ ${#TEST_RUNNER_CHILD_PIDS[@]} == 0 ]]
[[ ${#TEST_RUNNER_CHILD_PGIDS[@]} == 0 ]]
[[ ${#TEST_RUNNER_CHILD_COMPLETIONS[@]} == 0 ]]
[[ ${#TEST_RUNNER_CHILD_TOKENS[@]} == 0 ]]
[[ ${#TEST_RUNNER_CHILD_START_TIMES[@]} == 0 ]]
test_runner_cleanup
trap - EXIT
'''


import importlib.util

identity_spec = importlib.util.spec_from_file_location(
    "fixture_process_identity", pathlib.Path(library).parent.parent / "process-observer.py"
)
if identity_spec is None or identity_spec.loader is None:
    raise AssertionError("Independent process observer is unavailable")
identity_observer = importlib.util.module_from_spec(identity_spec)
identity_spec.loader.exec_module(identity_observer)


def running(pid: int, identity_token) -> bool:
    expected = os.fsencode(f"YTDLP_ARIA2_STUBBORN_FIXTURE_TOKEN={identity_token}")
    return identity_observer.token_process_is_live(pid, expected)


with identity_observer.runner_fixture_directory(tempfile.TemporaryDirectory(prefix="runner-signal-resistant-")) as temp_dir:
    root = pathlib.Path(temp_dir)
    marker = root / "child.pid"
    identity_token = str(root / "identity")
    environment = os.environ.copy()
    environment["YTDLP_ARIA2_STUBBORN_FIXTURE_TOKEN"] = identity_token
    child_pid = 0
    try:
        try:
            result = subprocess.run(
                ["bash", "-c", fixture, "bash", library, str(marker), sleep_path],
                env=environment,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=5,
                check=False,
            )
            if result.returncode != 0:
                raise AssertionError(
                    "signal-resistant fixture failed: "
                    + result.stderr.decode(errors="replace")
                )
        finally:
            with identity_observer.runner_fixture_cleanup():
                try:
                    with marker.open("rb") as stream:
                        record = stream.read(12)
                except FileNotFoundError:
                    pass
                else:
                    # The child writes its positive Linux PID and a single LF before exec.
                    published = int(record) if re.fullmatch(rb"[1-9][0-9]{0,9}\n", record) else 0
                    if not 1 <= published <= 0x7fffffff:
                        raise AssertionError("signal-resistant fixture published an invalid child PID")
                    child_pid = published
        if child_pid <= 0:
            raise AssertionError("signal-resistant fixture did not publish a positive child PID")
        deadline = time.monotonic() + 2
        while child_pid and running(child_pid, identity_token):
            if time.monotonic() >= deadline:
                raise AssertionError(
                    "test runner lost KILL escalation after the child removed "
                    "its runner token"
                )
            time.sleep(0.02)
    finally:
        with identity_observer.runner_fixture_cleanup():
            if child_pid > 0 and running(child_pid, identity_token):
                try:
                    os.kill(child_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
PY_SIGNAL_RESISTANT
}

test_startup_foreground_statuses() {
    python3 -I -B - "${SCRIPT_DIR}/lib/test-runner.sh" <<'PY_STARTUP_STATUS'
import ctypes
import os
from pathlib import Path
import re
import runpy
import signal
import sys
import tempfile
import time

library = Path(sys.argv[1])
runner_process = runpy.run_path(str(library.parents[1] / "process-observer.py"))["isolated_runner_process"]
source = library.read_text(encoding="utf-8")
opening = "test_runner_read_child_identity() {\n"
start = source.index(opening)
end = source.index("\n}\n", start) + 3
original_reader = source[start:end].replace(
    opening, "fixture_original_read_child_identity() {\n", 1,
)
if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
    raise OSError(ctypes.get_errno(), "test subreaper unavailable")


def identity(pid):
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    except (FileNotFoundError, ProcessLookupError):
        return None
    fields = text[text.rfind(") ") + 2:].split()
    return (pid, int(fields[19]), fields[0])


runner = r'''
set -Eeuo pipefail
set -m
umask 077
source "$1"
test_runner_initialize
export STARTUP_RUNNER_PID=$BASHPID
finish_fixture() {
    local status=$?
    local signal_name=TERM
    trap '' HUP INT TERM
    trap - EXIT
    ((status != 130)) || signal_name=INT
    if ! printf '%s %s\n' "$status" "$TEST_RUNNER_STARTING_CHILD" >"$STARTUP_CASE/state"; then
        ((status != 0)) || status=70
    fi
    if ! test_runner_cleanup "$signal_name" ||
        [[ -n $TEST_RUNNER_LOG_DIR || ${#TEST_RUNNER_CHILD_PIDS[@]} != 0 ]]; then
        ((status != 0)) || status=70
        exit "$status"
    fi
    if ! printf 'clean\n' >"$STARTUP_CASE/clean"; then
        ((status != 0)) || status=70
    fi
    exit "$status"
}
trap finish_fixture EXIT
trap 'test_runner_handle_signal HUP 129' HUP
trap 'test_runner_handle_signal INT 130' INT
trap 'test_runner_handle_signal TERM 143' TERM
'''
runner += original_reader
runner += r'''
test_runner_read_child_identity() {
    if [[ $STARTUP_STAGE == sleep && ! -e $STARTUP_CASE/poll-completed ]]; then
        return 1
    fi
    fixture_original_read_child_identity "$@"
}
if [[ $STARTUP_STAGE == rm-no-identity ]]; then
    _test_runner_launch_child() { return 0; }
fi
printf '%s\n' "$TEST_RUNNER_LOG_DIR" >"$STARTUP_CASE/log-dir"
test_runner_start_child 0 '' python3 "$STARTUP_WORKER" "$STARTUP_CASE"
if [[ $STARTUP_STAGE == poll ]]; then
    completed_slot=''
    status=0
    test_runner_wait_any completed_slot || status=$?
    [[ -n $completed_slot ]] || exit "$status"
fi
printf 'startup-ok\n'
test_runner_terminate_children TERM
'''
worker = '''import os
from pathlib import Path
import signal
import sys
import time
root = Path(sys.argv[1])
def interrupted(number, _frame):
    (root / "received").write_text(str(number))
    raise SystemExit(128 + number)
for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
    signal.signal(number, interrupted)
stat = Path(f"/proc/{os.getpid()}/stat").read_text()
start = stat[stat.rfind(") ") + 2:].split()[19]
record = root / "worker-record"
record.write_text(f"{os.getpid()} {start} {os.getppid()} {os.getpgrp()} {os.getsid(0)}")
record.replace(root / "worker")
while True:
    time.sleep(0.01)
'''
utility = '''import os
from pathlib import Path
import signal
import subprocess
import sys
import time
root = Path(os.environ["STARTUP_CASE"])
command, *arguments = sys.argv[1:]
stage = os.environ["STARTUP_STAGE"]
mode = os.environ["STARTUP_MODE"]
target = ((command == "sleep" and arguments == ["0.001"] and stage == "sleep")
          or (command == "sleep" and arguments == ["0.01"] and stage == "poll")
          or (command == "rm" and len(arguments) == 3 and arguments[:2] == ["-f", "--"]
              and arguments[2].endswith(".identity") and stage.startswith("rm")))
if not target:
    os.execv(f"/usr/bin/{command}", [command, *arguments])
if stage != "rm-no-identity":
    deadline = time.monotonic() + 3
    while not (root / "worker").exists():
        if time.monotonic() >= deadline:
            raise SystemExit("worker did not become ready before foreground utility")
        time.sleep(0.001)
(root / "poll-completed").touch()
status = 0
diagnostic = b""
if mode == "absent":
    Path(arguments[2]).unlink(missing_ok=True)
if mode in ("ok", "absent"):
    result = subprocess.run([f"/usr/bin/{command}", *arguments], capture_output=True)
    status, diagnostic = result.returncode, result.stderr
elif mode == "permission":
    Path(arguments[2]).touch()
    directory = Path(arguments[2]).parent
    directory.chmod(0o500)
    def unprivileged():
        if os.geteuid() == 0:
            os.setgroups([])
            os.setgid(65534)
            os.setuid(65534)
    try:
        result = subprocess.run(["/usr/bin/rm", *arguments], capture_output=True,
                                env=dict(os.environ, LC_ALL="C"), preexec_fn=unprivileged)
        status, diagnostic = result.returncode, result.stderr
    finally:
        directory.chmod(0o700)
    if status != 1 or b"Permission denied" not in diagnostic:
        raise SystemExit("permission negative control did not reject removal")
elif mode == "missing":
    result = subprocess.run(["/bin/bash", "-c", 'exec "$1"', "missing-command",
                             str(root / "nonexistent-command")], capture_output=True)
    status, diagnostic = result.returncode, result.stderr
else:
    status = 130 if mode == "interrupted" else 23
    diagnostic = b"" if mode == "interrupted" else f"controlled {command} failure\\n".encode()
    if mode in ("HUP", "INT", "TERM"):
        os.kill(int(os.environ["STARTUP_RUNNER_PID"]), getattr(signal, "SIG" + mode))
(root / "expected-stderr").write_bytes(diagnostic)
sys.stderr.buffer.write(diagnostic)
sys.stderr.buffer.flush()
raise SystemExit(status)
'''

with tempfile.TemporaryDirectory(prefix="runner-foreground-status-") as directory:
    root = Path(directory)
    runner_path = root / "runner.sh"
    runner_path.write_text(runner, encoding="utf-8")
    worker_path = root / "worker.py"
    worker_path.write_text(worker, encoding="ascii")
    utility_path = root / "utility.py"
    utility_path.write_text(utility, encoding="ascii")
    binary_dir = root / "bin"
    binary_dir.mkdir()
    for command in ("sleep", "rm"):
        executable = binary_dir / command
        executable.write_text(
            '#!/bin/bash\nexec python3 "$STARTUP_UTILITY" ' + command + ' "$@"\n',
            encoding="ascii",
        )
        executable.chmod(0o700)
    cases = [(stage, mode) for stage in ("sleep", "rm", "rm-no-identity")
             for mode in ("ok", "failure", "missing", "HUP", "INT", "TERM")]
    cases += [(stage, mode) for stage in ("rm", "rm-no-identity")
              for mode in ("absent", "permission")]
    # A poll can report terminal INT without Bash dispatching the runner trap.
    # Keep ordinary utility failures distinct from a completed child status.
    cases += [("poll", mode) for mode in ("interrupted", "failure", "missing", "HUP", "INT", "TERM")]
    for index, (stage, mode) in enumerate(cases):
        case = root / str(index)
        case.mkdir()
        scratch = case / "logs"
        scratch.mkdir(mode=0o700)
        scratch_identity = scratch.lstat()
        environment = dict(os.environ, TMPDIR=str(scratch), STARTUP_CASE=str(case),
                           STARTUP_STAGE=stage, STARTUP_MODE=mode,
                           STARTUP_WORKER=str(worker_path), STARTUP_UTILITY=str(utility_path),
                           PATH=f"{binary_dir}:{os.environ['PATH']}")
        with runner_process(["bash", str(runner_path), str(library)],
                            env=environment, start_new_session=True) as process:
            stdout, stderr = process.communicate(timeout=8)
            expected = (128 + getattr(signal, "SIG" + mode) if mode in ("HUP", "INT", "TERM")
                        else 130 if mode == "interrupted"
                        else 23 if mode == "failure" else 127 if mode == "missing"
                        else 1 if mode == "permission" else 70 if stage == "rm-no-identity" else 0)
            expected_stdout = b"startup-ok\n" if expected == 0 else b""
            expected_stderr = (case / "expected-stderr").read_bytes()
            if (process.returncode != expected or stdout != expected_stdout
                    or stderr != expected_stderr):
                raise AssertionError(f"{stage}/{mode}: status={process.returncode}, expected={expected}, "
                                     f"stdout={stdout!r}, stderr={stderr!r}, expected_stderr={expected_stderr!r}")
            if (case / "state").read_bytes() != f"{expected} false\n".encode("ascii"):
                raise AssertionError(f"{stage}/{mode}: startup transition was left open")
            if (case / "clean").read_bytes() != b"clean\n":
                raise AssertionError(f"{stage}/{mode}: cleanup did not finish")
            # Verify the original private parent, even if the reported leaf is wrong.
            if (not re.fullmatch(re.escape(os.fsencode(scratch)) + rb"/tmp\.[A-Za-z0-9]{10}\n",
                                 (case / "log-dir").read_bytes())
                    or not os.path.samestat(scratch_identity, scratch.lstat()) or os.listdir(scratch)):
                raise AssertionError(f"{stage}/{mode}: invalid scratch receipt or surviving logs")
            if (case / "worker").exists() != (stage != "rm-no-identity"):
                raise AssertionError(f"{stage}/{mode}: unexpected worker registration state")
            if stage != "rm-no-identity":
                pid, start_time, parent, pgid, sid = map(int, (case / "worker").read_text().split())
                if not (parent == pgid == sid and pid != pgid):
                    raise AssertionError(f"{stage}/{mode}: worker escaped its supervisor session")
                current = identity(pid)
                if current and current[:2] == (pid, start_time):
                    raise AssertionError(f"{stage}/{mode}: original worker survived")
                if mode in ("HUP", "INT", "TERM", "interrupted"):
                    expected_signal = signal.SIGINT if mode == "interrupted" else getattr(signal, "SIG" + mode)
                    if (case / "received").read_text() != str(int(expected_signal)):
                        raise AssertionError(f"{stage}/{mode}: deferred signal was replaced by utility status")

print("Foreground startup/poll statuses, removal errors, deferred signals and cleanup passed.")
PY_STARTUP_STATUS
}

test_monitor_runner_session_handoff() {
    python3 -I -B - "${SCRIPT_DIR}" <<'PY_MONITOR_HANDOFF'
import ctypes
import fcntl
import json
import os
from pathlib import Path
import pty
import signal
import subprocess
import sys
import termios
import tempfile
import time

scripts = Path(sys.argv[1])
library = scripts / "lib/test-runner.sh"
fatal_signals = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
first_fatal_signal = None


class Interrupted(BaseException):
    def __init__(self, number):
        self.number = number


def interrupted(number, _frame):
    global first_fatal_signal
    if first_fatal_signal is None:
        first_fatal_signal = number
    raise Interrupted(first_fatal_signal)


for fatal_signal in fatal_signals:
    signal.signal(fatal_signal, interrupted)
if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
    raise OSError(ctypes.get_errno(), "test subreaper unavailable")


def identity(pid):
    try:
        value = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    except (FileNotFoundError, ProcessLookupError):
        return None
    fields = value[value.rfind(") ") + 2:].split()
    return (pid, int(fields[19]), fields[0], int(fields[1]),
            int(fields[2]), int(fields[3]))


def still_owned(record):
    current = identity(record[0])
    return current if current and current[:2] == record[:2] else None


def assert_stopped(record, context):
    current = still_owned(record)
    if not current or current[2] == "Z":
        return
    try:
        status = Path(f"/proc/{record[0]}/status").read_text(encoding="ascii")
    except (FileNotFoundError, ProcessLookupError):
        status = ""
    # Bind signal metadata to the same original process across the two reads.
    current = still_owned(record)
    if not current or current[2] == "Z":
        return
    pending = [line.split()[1] for line in status.splitlines()
               if line.startswith(("SigPnd:", "ShdPnd:"))]
    if any(int(mask, 16) & (1 << (signal.SIGKILL - 1)) for mask in pending):
        # Reaping the leader and draining its pipes can precede a descendant's
        # final transition to Z. Allow only an already pending, uncatchable
        # KILL to finish; a live unsignaled descendant still fails immediately.
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            time.sleep(0.005)
            current = still_owned(record)
            if not current or current[2] == "Z":
                return
    raise AssertionError(
        f"{context} left an original child alive: record={record}, "
        f"current={current}, pending={pending}, status={status!r}"
    )


def wait_marker(path, process):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if path.exists() and path.stat().st_size:
            return path.read_text(encoding="ascii").split()
        if process.poll() is not None:
            raise AssertionError(f"monitor runner exited before {path.name}")
        time.sleep(0.005)
    raise AssertionError(f"monitor runner did not publish {path.parent.name}/{path.name}")


def terminal_failure_evidence(case, process, records, events, master, error):
    # Capture the failed application state before releasing a barrier, signaling
    # any rescue target, or harvesting an orphan through this test's subreaper.
    observed = []
    selected = list(records)
    if process is not None and process.poll() is None:
        runner_record = identity(process.pid)
        if runner_record:
            selected.append(runner_record)
    for record in selected:
        current = still_owned(record)
        row = {"original": record, "current": current}
        if current:
            try:
                row["status"] = Path(f"/proc/{record[0]}/status").read_text(encoding="ascii")
                row["fds"] = {path.name: os.readlink(path)
                              for path in Path(f"/proc/{record[0]}/fd").iterdir()}
            except OSError as observation_error:
                row["observation_error"] = str(observation_error)
        observed.append(row)
    try:
        foreground = os.tcgetpgrp(master)
    except OSError:
        foreground = None
    terminal_output = bytearray()
    os.set_blocking(master, False)
    while True:
        try:
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        terminal_output.extend(chunk)
    print(json.dumps({"terminal_case": case.name, "verdict": "FAIL-before-rescue",
                      "error": str(error), "monotonic_ns": time.monotonic_ns(),
                      "events": events, "foreground": foreground, "processes": observed,
                      "terminal_output": terminal_output.decode(errors="replace")}),
          file=sys.stderr, flush=True)


def assert_monitor_output(returncode, expected, stdout, expected_stdout, stderr):
    if returncode != expected:
        raise AssertionError(f"monitor status changed: {returncode} != {expected}")
    if stdout != expected_stdout:
        raise AssertionError(f"monitor stdout changed: {stdout!r}")
    if stderr:
        raise AssertionError(f"monitor emitted unexpected stderr: {stderr!r}")


def stop(process, records):
    if process is None:
        return
    previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, fatal_signals)
    try:
        # Retain direct-child identities before interrupting the nested runner.
        # Its private-session children must also be cleaned if its own handler
        # is the behavior broken by a negative control.
        if process.poll() is None:
            try:
                children = Path(f"/proc/{process.pid}/task/{process.pid}/children").read_text()
            except FileNotFoundError:
                children = ""
            for child in children.split():
                record = identity(int(child))
                if record and record[3] == process.pid:
                    records.append(record)
            process.terminate()
            try:
                process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        for record in records:
            current = still_owned(record)
            if current and current[2] != "Z":
                try:
                    if current[0] == current[4] == current[5]:
                        os.killpg(current[0], signal.SIGKILL)
                    else:
                        os.kill(current[0], signal.SIGKILL)
                except ProcessLookupError:
                    pass
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=3)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                child, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if child == 0:
                time.sleep(0.005)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)


def finish_monitor_case(case, process, records, *, terminal=None):
    """Keep the original verdict while attempting each independent release."""
    primary = sys.exception()
    first = primary

    def attempt(label, operation, *arguments):
        nonlocal first
        try:
            operation(*arguments)
        except BaseException as error:
            if first is None:
                first = error
            else:
                first.add_note(f"Monitor fixture {label} also failed.")

    if terminal is not None:
        master, slave, events = terminal
        if primary is not None:
            attempt("terminal observation", terminal_failure_evidence,
                    case, process, records, events, master, primary)
    attempt("barrier release", (case / "release").touch)
    attempt("process collection", stop, process, records)
    if terminal is not None:
        attempt("slave close", os.close, slave)
        attempt("master close", os.close, master)
    if primary is None and first is not None:
        raise first


mode_observer = r'''
set -euo pipefail
set +m
source() {
    builtin source "$@"
    if [[ $1 == */lib/test-runner.sh ]]; then
        test_runner_initialize() {
            [[ $- == *m* ]] || exit 91
            printf 'monitor active\n'
            exit 0
        }
    fi
}
source "$@"
'''

runner = r'''
set -Eeuo pipefail
set -m
umask 077
source "$1"
test_runner_initialize
trap test_runner_exit_cleanup EXIT
trap 'test_runner_handle_signal HUP 129' HUP
trap 'test_runner_handle_signal INT 130' INT
trap 'test_runner_handle_signal TERM 143' TERM
test_runner_start_child 0 '' python3 "$2" "$3" "$4"
printf '%s %s %s\n' "${TEST_RUNNER_CHILD_PIDS[0]}" \
    "${TEST_RUNNER_CHILD_PGIDS[0]}" "${TEST_RUNNER_CHILD_START_TIMES[0]}" >"$3/supervisor"
if [[ -f $3/parent-stderr ]]; then
    cat -- "$3/parent-stderr" >&2
fi
if [[ $4 == long ]]; then
    # Probe the requested handoff phase, not whichever group won the race
    # with interpreter startup. The runner is itself a dedicated session.
    for _ in {1..400}; do
        [[ -s $3/gate ]] && break
        sleep 0.005
    done
    [[ -s $3/gate ]] || exit 70
    own_start=''
    IFS= test_runner_read_start_time own_start "$BASHPID"
    IFS=: test_runner_pid_has_group_identity "$BASHPID" "$BASHPID" '' "$own_start"
    active_start=''
    IFS= test_runner_read_active_child_start_time active_start "${TEST_RUNNER_CHILD_PIDS[0]}" "$BASHPID"
    [[ ${active_start} == "${TEST_RUNNER_CHILD_START_TIMES[0]}" ]] || exit 70
    if test_runner_pid_has_group_identity \
        "${TEST_RUNNER_CHILD_PIDS[0]}" "${TEST_RUNNER_CHILD_PGIDS[0]}" \
        "${TEST_RUNNER_CHILD_TOKENS[0]}" "${TEST_RUNNER_CHILD_START_TIMES[0]}"; then
        printf 'accepted\n' >"$3/group-identity"
    else
        printf 'refused %s\n' "$?" >"$3/group-identity"
    fi
fi
status=0
test_runner_wait_child 0 || status=$?
exit "$status"
'''

fixture_source = '''import os
from pathlib import Path
import sys
import time
root = Path(sys.argv[1])
stat = Path(f"/proc/{os.getpid()}/stat").read_text(encoding="ascii")
start = stat[stat.rfind(") ") + 2:].split()[19]
record = root / "fixture-record"
record.write_text(
    f"{os.getpid()} {os.getppid()} {os.getpgrp()} {os.getsid(0)} {start}"
)
record.replace(root / "fixture")
if (root / "child-stderr").exists():
    sys.stderr.buffer.write((root / "child-stderr").read_bytes())
    sys.stderr.buffer.flush()
if sys.argv[2] == "long":
    time.sleep(8)
else:
    print("fixed-output", flush=True)
    raise SystemExit(int(sys.argv[2]))
'''

source = library.read_text(encoding="utf-8")
gate_definition = '''
def monitor_handoff_gate(stage):
    from pathlib import Path
    root = Path(os.environ["MONITOR_HANDOFF_ROOT"])
    if os.environ["MONITOR_HANDOFF_STAGE"] != stage:
        return
    (root / "gate").write_text(f"{os.getpid()} {os.getpgrp()} {os.getsid(0)}")
    deadline = time.monotonic() + 5
    while not (root / "release").exists():
        if time.monotonic() >= deadline:
            os._exit(70)
        time.sleep(0.005)

'''
anchor = "previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, managed_signals)\n"
before = "    if os.getpgrp() == os.getpid():\n"
after = "    os.setsid()\n"
for fragment in (anchor, before, after):
    if source.count(fragment) != 1:
        raise AssertionError("supervisor handoff instrumentation anchor changed")
gated_source = source.replace(anchor, anchor + gate_definition)
gated_source = gated_source.replace(before, '    monitor_handoff_gate("before")\n' + before)
gated_source = gated_source.replace(after, '    monitor_handoff_gate("after")\n' + after)
# The registered direct child is still alive at this gate. Delayed discovery
# of orphaned group members must not postpone delivery to that known child.
# Keep the original pending-signal deadline; model a slow unrelated /proc scan
# only on the fallback that should not be needed before the gate is released.
scan_anchor = 'test_runner_group_has_token() {\n'
if gated_source.count(scan_anchor) != 1:
    raise AssertionError("group discovery instrumentation anchor changed")
gated_source = gated_source.replace(
    scan_anchor,
    scan_anchor + '''    if [[ ! -e ${MONITOR_HANDOFF_ROOT}/release ]]; then
        : >"${MONITOR_HANDOFF_ROOT}/unnecessary-group-discovery"
        sleep 1
    fi
''',
)

try:
    with tempfile.TemporaryDirectory(prefix="runner-monitor-handoff-") as directory:
        root = Path(directory)
        fixture = root / "fixture.py"
        fixture.write_text(fixture_source, encoding="ascii")
        # Match the real runner entry points: Bash 5.2 can print its own job
        # notifications for a -c command string even when script files stay
        # silent. Keep monitor mode and the strict stderr assertion unchanged.
        runner_script = root / "monitor-runner.sh"
        runner_script.write_text(runner, encoding="ascii")
        gated_library = root / "gated-library.sh"
        gated_library.write_text(gated_source, encoding="utf-8")
        # The actual entry points stop before initialization launches children.
        # A present inert ShellCheck command also permits this observation on a
        # host where only the focused runner suite's dependencies are installed.
        mock_bin = root / "bin"
        mock_bin.mkdir()
        mock_shellcheck = mock_bin / "shellcheck"
        mock_shellcheck.write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
        mock_shellcheck.chmod(0o700)
        environment = dict(os.environ, PATH=f"{mock_bin}:{os.environ['PATH']}")
        for entrypoint, arguments in (
            ("run-all.sh", ["--jobs", "1"]),
            ("repeat-qualification.sh", ["--runs", "1", "--jobs", "1", "--", "true"]),
        ):
            result = subprocess.run(
                ["bash", "-c", mode_observer, "monitor-mode-observer",
                 str(scripts / entrypoint), *arguments],
                env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=5, check=False,
            )
            if result.returncode != 0 or result.stdout != b"monitor active\n" or result.stderr:
                raise AssertionError(f"{entrypoint} did not enable monitor mode before initialization")

        cases = [("0", None, None, b""), ("7", None, None, b"")] + [
            (stage, fatal, None, b"")
            for stage in ("before", "after") for fatal in fatal_signals
        ]
        # Exercise the real stderr path, including a forged native-looking
        # notification. No diagnostic is filtered or accepted as job control.
        cases += [("0", None, "child", diagnostic) for diagnostic in (
            b"warning: fixture diagnostic\n", b"error: fixture diagnostic\n",
            b"Traceback (most recent call last):\n", b"permission denied\n",
            b"bash: wait: invalid child\n", b"bash: kill: no such process\n",
            b'[1]+  Done                    _test_runner_launch_child "${child_token}" '
            b'"${identity_file}" "${completion_file}" "$@"\n',
        )]
        cases.append(("0", None, "parent", b"Error: runner diagnostic\n"))
        for index, (stage, fatal, diagnostic_source, diagnostic) in enumerate(cases):
            case = root / str(index)
            case.mkdir()
            if diagnostic_source:
                (case / f"{diagnostic_source}-stderr").write_bytes(diagnostic)
            environment = dict(os.environ, TMPDIR=str(case),
                               YTDLP_ARIA2_TEST_RUNNER_TERMINATION_POLL_ATTEMPTS="10",
                               MONITOR_HANDOFF_ROOT=str(case), MONITOR_HANDOFF_STAGE=stage)
            process = None
            records = []
            try:
                # Defer fatal handlers across creation and cleanup registration.
                previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, fatal_signals)
                try:
                    process = subprocess.Popen(
                        ["bash", str(runner_script),
                         str(gated_library if fatal else library), str(fixture),
                         str(case), "long" if fatal else stage],
                        env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        start_new_session=True,
                        # This single-threaded controller blocks only its own
                        # registration window, not the nested runner's signals.
                        preexec_fn=lambda: signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask),
                    )
                finally:
                    signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
                if fatal:
                    pid, pgid, sid = map(int, wait_marker(case / "gate", process))
                    record = identity(pid)
                    if (record is None or record[1] <= 0 or record[2] == "Z"
                            or record[3:] != (process.pid, pgid, sid)):
                        raise AssertionError("gate does not identify a live direct supervisor")
                    records.append(record)
                    if stage == "before" and not (pid == pgid and pid != sid == process.pid):
                        raise AssertionError("monitor launcher did not precede its dedicated session")
                    if stage == "after" and not (pid != pgid and pgid == sid == process.pid):
                        raise AssertionError("monitor launcher did not rejoin its parent group")
                    if wait_marker(case / "group-identity", process) != ["refused", "1"]:
                        raise AssertionError("expected a predicate refusal of the pre-session group")
                    expected_supervisor = f"{pid} {pid} {record[1]}\n".encode("ascii")
                    current = still_owned(record)
                    if ((case / "supervisor").read_bytes() != expected_supervisor
                            or not current or current[2] == "Z" or current[3:] != record[3:]):
                        raise AssertionError("monitor did not retain the gated supervisor identity")
                    process.send_signal(fatal)
                    deadline = time.monotonic() + 0.8
                    while time.monotonic() < deadline:
                        status = Path(f"/proc/{pid}/status").read_text(encoding="ascii")
                        pending = [line.split()[1] for line in status.splitlines()
                                   if line.startswith(("SigPnd:", "ShdPnd:"))]
                        if any(int(mask, 16) & (1 << (fatal - 1)) for mask in pending):
                            break
                        time.sleep(0.005)
                    else:
                        raise AssertionError("first fatal signal did not reach the gated supervisor")
                    (case / "release").touch()
                    expected = 128 + fatal
                else:
                    expected = int(stage)
                stdout, stderr = process.communicate(timeout=4)
                expected_stdout = b"" if fatal else b"fixed-output\n"
                if diagnostic:
                    if (process.returncode != expected or stdout != expected_stdout
                            or stderr != diagnostic):
                        raise AssertionError("stderr negative control lost its exact diagnostic")
                    try:
                        assert_monitor_output(process.returncode, expected, stdout,
                                              expected_stdout, stderr)
                    except AssertionError:
                        pass
                    else:
                        raise AssertionError("monitor accepted a real stderr diagnostic")
                else:
                    assert_monitor_output(process.returncode, expected, stdout,
                                          expected_stdout, stderr)
                supervisor_pid, supervisor_pgid, supervisor_start = map(
                    int, (case / "supervisor").read_text(encoding="ascii").split()
                )
                if (supervisor_pid <= 0 or supervisor_start <= 0 or supervisor_pid != supervisor_pgid
                        or (fatal and (supervisor_pid, supervisor_start) != record[:2])):
                    raise AssertionError("monitor replaced its authenticated supervisor")
                records.append((supervisor_pid, supervisor_start, None, process.pid,
                                supervisor_pgid, supervisor_pgid))
                if not fatal and not (case / "fixture").exists():
                    raise AssertionError("monitor command did not publish its identity")
                if (case / "fixture").exists():
                    command_pid, command_parent, final_pgid, final_sid, command_start = map(
                        int, (case / "fixture").read_text(encoding="ascii").split()
                    )
                    if command_parent != supervisor_pid:
                        raise AssertionError("monitor command changed its recorded identity")
                    records.append((command_pid, command_start, None, command_parent,
                                    final_pgid, final_sid))
                    if (final_pgid != final_sid or final_pgid != supervisor_pid
                            or final_pgid == command_pid):
                        raise AssertionError("command did not run in its supervisor's private session")
                    if fatal and final_pgid != pid:
                        raise AssertionError("session creation replaced the authenticated supervisor PID")
                for record in records:
                    assert_stopped(record, f"monitor case {index} stage={stage} signal={fatal}")
            finally:
                finish_monitor_case(case, process, records)

        # A terminal sends INT to the foreground utility's group, which differs
        # from a kill(INT) directed at the monitor-mode runner itself. Exercise
        # the resulting EXIT path with both actual executable entry points.
        terminal_fixture = root / "terminal-fixture.py"
        terminal_fixture.write_text('''import os
from pathlib import Path
import signal
import subprocess
import sys
import time

root = Path(sys.argv[1])
signal.signal(signal.SIGTERM, signal.SIG_IGN)
if len(sys.argv) > 2:
    try:
        # The parent can send INT as soon as the PID becomes visible.
        (root / "descendant").write_text(str(os.getpid()))
        while True:
            time.sleep(0.01)
    except KeyboardInterrupt:
        (root / "descendant-int").touch()
        raise SystemExit(130)

child = subprocess.Popen([sys.executable, __file__, str(root), "child"])
try:
    (root / "fixture").write_text(f"{os.getpid()} {os.getpgrp()} {os.getsid(0)}")
    while True:
        time.sleep(0.01)
except KeyboardInterrupt:
    (root / "received-int").touch()
finally:
    (root / "finally").write_text("ready")
    deadline = time.monotonic() + 3
    while not (root / "release").exists() and time.monotonic() < deadline:
        time.sleep(0.005)
    child.wait(timeout=1)
''', encoding="ascii")
        terminal_bin = root / "terminal-bin"
        terminal_bin.mkdir()
        # A finished neighbour is collected before the scheduler polls. Hold
        # the other three mock commands under their real supervisors until INT
        # so reaching the poll cannot require launching the entire manifest.
        terminal_peer = terminal_bin / "hold-peer"
        terminal_peer.write_text('''#!/bin/bash
[[ $TERMINAL_STAGE == poll ]] || exit 0
printf '%s' "$$" >"$TERMINAL_CASE/peer-$1"
exec /usr/bin/sleep 15
''', encoding="ascii")
        terminal_check = terminal_bin / "shellcheck"
        terminal_check.write_text('''#!/bin/bash
[[ $# == 1 && $1 == --version ]] && exit 0
[[ $1 == -x && $2 == -o && $3 == all && $4 == -- ]] || exit 91
exec hold-peer shellcheck
''', encoding="ascii")
        terminal_bash = terminal_bin / "bash"
        terminal_bash.write_text('''#!/bin/bash
if [[ ${2:-} == ./scripts/check-shell-format.sh ]]; then
    exec /usr/bin/python3 "$TERMINAL_FIXTURE" "$TERMINAL_CASE"
fi
if [[ ${2:-} == ./test-static.sh ]]; then exec hold-peer static; fi
exit 0
''', encoding="ascii")
        terminal_python = terminal_bin / "python3"
        terminal_python.write_text('''#!/bin/bash
if [[ ${1:-} == -B && ${2:-} == ./tests/ci-validation-integration.py ]]; then exec hold-peer ci; fi
if [[ ${1:-} == -B && ${2:-} == ./tests/*-integration.py ]]; then exit 0; fi
exec /usr/bin/python3 "$@"
''', encoding="ascii")
        terminal_sleep = terminal_bin / "sleep"
        terminal_sleep.write_text('''#!/bin/bash
# Hold one selected poll, so a real terminal INT has a stable target.
duration=0.01
[[ $TERMINAL_STAGE != registration ]] || duration=0.001
if [[ $TERMINAL_STAGE != removal && $# == 1 && $1 == "$duration" &&
    ! -e $TERMINAL_CASE/foreground ]]; then
    printf '%s' "$$" >"$TERMINAL_CASE/foreground"
    exec /usr/bin/sleep 5
fi
exec /usr/bin/sleep "$@"
''', encoding="ascii")
        terminal_rm = terminal_bin / "rm"
        terminal_rm.write_text('''#!/bin/bash
if [[ $TERMINAL_STAGE == removal && $# == 3 && $1 == -f && $2 == -- &&
    $3 == */child-*.identity && ! -e $TERMINAL_CASE/foreground ]]; then
    printf '%s' "$$" >"$TERMINAL_CASE/foreground"
    exec /usr/bin/sleep 5
fi
exec /usr/bin/rm "$@"
''', encoding="ascii")
        terminal_environment = root / "terminal-environment.sh"
        terminal_environment.write_text('''source() {
    builtin source "$@"
    if [[ $1 == */lib/test-runner.sh && $TERMINAL_STAGE == registration ]]; then
        # Delay only the parent's handoff observation, as a slow child-side
        # publication would. EXIT must still own the directly launched child.
        test_runner_read_child_identity() { return 1; }
    fi
}
''', encoding="ascii")
        for executable in (terminal_bash, terminal_python, terminal_sleep, terminal_rm, terminal_peer, terminal_check):
            executable.chmod(0o700)

        for entrypoint in ("run-all.sh", "repeat-qualification.sh"):
            for stage, repeated in (("poll", False), ("poll", True),
                                    ("registration", False), ("removal", False)):
                case = root / f"terminal-{entrypoint}-{stage}-{repeated}"
                case.mkdir()
                environment = dict(
                    os.environ, TMPDIR=str(case),
                    PATH=f"{terminal_bin}:{mock_bin}:/usr/bin:/bin",
                    TERMINAL_FIXTURE=str(terminal_fixture), TERMINAL_CASE=str(case),
                    TERMINAL_STAGE=stage, BASH_ENV=str(terminal_environment),
                    YTDLP_ARIA2_TEST_RUNNER_TERMINATION_POLL_ATTEMPTS="20",
                )
                arguments = (["--fast", "--jobs", "4"] if entrypoint == "run-all.sh"
                             else ["--runs", "1", "--jobs", "1", "--",
                                   "/usr/bin/python3", str(terminal_fixture), str(case)])
                process = None
                records = []
                events = [(time.monotonic_ns(), "case-start")]
                master, slave = pty.openpty()
                try:
                    previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, fatal_signals)
                    try:
                        def terminal_child():
                            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
                            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)

                        process = subprocess.Popen(
                            ["/bin/bash", str(scripts / entrypoint), *arguments],
                            env=environment, stdin=slave, stdout=subprocess.DEVNULL,
                            # Bash uses its stderr terminal for foreground
                            # job control; a pipe would exercise another path.
                            stderr=slave, start_new_session=True,
                            preexec_fn=terminal_child,
                        )
                    finally:
                        signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
                    command_pid, pgid, sid = map(int, wait_marker(case / "fixture", process))
                    descendant_pid = int(wait_marker(case / "descendant", process)[0])
                    events.append((time.monotonic_ns(), "fixture-and-descendant-ready"))
                    for pid in (pgid, command_pid, descendant_pid):
                        record = identity(pid)
                        if record is None:
                            raise AssertionError("terminal fixture identity disappeared")
                        records.append(record)
                    if pgid != sid or pgid in (command_pid, process.pid):
                        raise AssertionError("terminal fixture lacks a private supervised session")
                    poll_pid = int(wait_marker(case / "foreground", process)[0])
                    deadline = time.monotonic() + 3
                    peers = [case / f"peer-{name}" for name in ("static", "shellcheck", "ci")] \
                        if entrypoint == "run-all.sh" and stage == "poll" else []
                    pending_peers = peers
                    while time.monotonic() < deadline:
                        pending_peers = [path for path in pending_peers
                                         if not path.is_file() or not path.stat().st_size]
                        if pending_peers:
                            time.sleep(0.001)
                            continue
                        foreground = os.tcgetpgrp(master)
                        record = identity(foreground)
                        try:
                            argv = Path(f"/proc/{foreground}/cmdline").read_bytes().split(b"\0")
                        except (FileNotFoundError, ProcessLookupError):
                            continue
                        # Observe the registered poll after exec, with enough
                        # time left that it cannot finish before terminal INT.
                        if (record and record[3] == process.pid and
                                foreground == poll_pid and
                                argv[:2] == [b"/usr/bin/sleep", b"5"]):
                            groups = {pgid}
                            for path in peers:
                                peer = identity(int(path.read_text(encoding="ascii")))
                                leader = identity(peer[3]) if peer else None
                                if (not peer or not leader or peer[2] in ("X", "Z") or
                                        leader[3] != process.pid or leader[0] in groups or
                                        peer[4:] != (leader[0], leader[0]) or leader[4:] != peer[4:]):
                                    raise AssertionError(f"unconfirmed terminal peer {path.name}")
                                groups.add(leader[0])
                                records.extend((leader, peer))
                            events.append((time.monotonic_ns(), "terminal-int", foreground))
                            os.write(master, b"\x03")
                            break
                        time.sleep(0.001)
                    else:
                        if pending_peers:
                            raise AssertionError(f"terminal peer marker missing: {pending_peers[0].name}")
                        raise AssertionError("terminal runner never exposed a foreground scheduler poll")
                    wait_marker(case / "finally", process)
                    events.append((time.monotonic_ns(), "fixture-finally-ready"))
                    if not (case / "received-int").exists():
                        raise AssertionError("terminal Ctrl+C was not relayed as INT")
                    if repeated:
                        status = Path(f"/proc/{process.pid}/status").read_text(encoding="ascii")
                        ignored = next(line.split()[1] for line in status.splitlines()
                                       if line.startswith("SigIgn:"))
                        required = sum(1 << (number - 1) for number in fatal_signals)
                        if int(ignored, 16) & required != required:
                            raise AssertionError("terminal EXIT cleanup lacks its repeated-signal guard")
                        os.write(master, b"\x03")
                        events.append((time.monotonic_ns(), "second-terminal-int"))
                        time.sleep(0.15)
                        if process.poll() is not None:
                            raise AssertionError("second terminal Ctrl+C interrupted child cleanup")
                    (case / "release").touch()
                    events.append((time.monotonic_ns(), "cleanup-barrier-released"))
                    process.communicate(timeout=4)
                    events.append((time.monotonic_ns(), "parent-exit", process.returncode))
                    os.set_blocking(master, False)
                    terminal_output = bytearray()
                    while True:
                        try:
                            chunk = os.read(master, 4096)
                        except BlockingIOError:
                            break
                        if not chunk:
                            break
                        terminal_output.extend(chunk)
                    if (process.returncode != 130 or
                            terminal_output.replace(b"^C", b"").strip()):
                        raise AssertionError("terminal cancellation changed status or emitted diagnostics")
                    if not (case / "descendant-int").exists():
                        raise AssertionError("terminal INT did not reach the same-group descendant")
                    for record in records:
                        assert_stopped(
                            record, f"terminal case {entrypoint} stage={stage} repeated={repeated}",
                        )
                finally:
                    finish_monitor_case(case, process, records, terminal=(master, slave, events))
except Interrupted as error:
    raise SystemExit(128 + error.number)

print("Monitor script entry points, identities, strict stderr controls, fatal signals and terminal Ctrl+C passed.")
PY_MONITOR_HANDOFF
}

test_real_tool_engine_supervision() {
    python3 -I -B - "${SCRIPT_DIR}/.." <<'PY_REAL_SUPERVISION'
import ast
import ctypes
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import types

project = Path(sys.argv[1])
source = (project / "tests/real-tools-integration.sh").read_text(encoding="utf-8")
body = source.split("<<'PY_EXISTING_ASSEMBLED'\n", 1)[1].split("\nPY_EXISTING_ASSEMBLED", 1)[0]
function = next(node for node in ast.parse(body).body
                if isinstance(node, ast.FunctionDef) and node.name == "capture_engine")
implementation = compile(ast.Module(body=[function], type_ignores=[]), "real-tool-supervision", "exec")
engine_source = (project / "src/download-video.sh").read_text(encoding="utf-8")
if not engine_source.endswith('main "$@"\n'):
    raise AssertionError("engine entrypoint changed")
engine_source = engine_source[:-len('main "$@"\n')]
main_body = engine_source.split("\nmain() {\n", 1)[1]
traps = main_body.split("\n\n", 1)[0]
if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
    raise OSError(ctypes.get_errno(), "test subreaper unavailable")

with tempfile.TemporaryDirectory(prefix="real-tool-supervision-") as directory:
    base = Path(directory)
    engine = base / "engine.sh"
    engine.write_text(engine_source + "\n" + (project / "src/private-process-signals.sh").read_text() + "\n" + traps + '''
OUTPUT_LOCK_ROOT=$1
export ENGINE_FIXTURE_PID=$$
run_supervised_command python3 "$2"
exit "${DOWNLOAD_STATUS}"
''', encoding="utf-8")
    worker = base / "worker.py"
    worker.write_text('''import os, signal, time
from pathlib import Path
root = Path(os.environ["ENGINE_SUPERVISION_CASE"])
def stopped(number, _frame):
    (root / "signal").write_text(str(number))
    raise SystemExit(128 + number)
for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
    signal.signal(number, stopped)
mode = os.environ.get("IDENTITY_PUBLICATION_CASE", "normal")
record = f"{os.getpid()} {os.getpgrp()} {os.getsid(0)}"
if mode == "paused-third":
    record = f"{os.getpid()} {os.getpgrp()} {os.getsid(0):02d}"
invalid = {"empty": "", "truncated": "1 2", "extra": record + " 4",
           "non-numeric": "1 2 nope", "zero": "0 0 0",
           "oversized": "9" * 129,
           "partial-third": f"{os.getpid()} {os.getpgrp()} 0{str(os.getsid(0))[:-1]}",
           "inconsistent": f"{os.getpid()} {os.getpgrp()} {os.getsid(0) + 1}",
           "foreign": f"{os.environ['ENGINE_FIXTURE_PID']} {os.getpgrp()} {os.getsid(0)}"}
record = invalid.get(mode, record)
# One worker owns this name in its private case directory. Closing a sibling
# temporary before replacement makes final-name existence a publication event.
temporary = root / ("worker" if mode == "legacy-empty" else "worker-record")
with temporary.open("w", encoding="ascii") as stream:
    if mode in ("paused-empty", "paused-third", "legacy-empty", "absent", "stopped"):
        if mode == "paused-third":
            stream.write(record[:-1])
            stream.flush()
        (root / "prepared").touch()
        if mode == "stopped":
            raise SystemExit(23)
        if os.read(int(os.environ["IDENTITY_RELEASE_FD"]), 1) != b"G":
            raise SystemExit(24)
        if mode == "paused-third":
            record = record[-1:]
    stream.write(record)
temporary.replace(root / "worker")
while True:
    time.sleep(0.01)
''', encoding="ascii")

    cases = [("timeout", None, False), ("registration-int", signal.SIGINT, True)]
    cases += [(f"active-{number}", number, False)
              for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)]
    cases.append(("active-integer-hup", int(signal.SIGHUP), False))
    invalid_cases = ("empty", "truncated", "extra", "non-numeric", "zero", "oversized",
                     "partial-third", "inconsistent", "foreign", "legacy-empty")
    cases += [(mode, signal.SIGINT, True)
              for mode in ("paused-empty", "paused-third", *invalid_cases, "absent", "stopped")]
    for label, fatal, at_registration in cases:
        root = base / label
        root.mkdir(mode=0o700)
        if base.stat().st_mode & 0o077 or root.stat().st_mode & 0o077:
            raise AssertionError("engine identity fixture directory is not private")
        observed = []
        active = []
        release_read, release_write = os.pipe()
        pending_checked = False

        def identity_error(process, phase, content=b""):
            return AssertionError(
                f"{label}: phase={phase}; content={content[:128]!r}; "
                f"fields={len(content.split())}; engine_status={process.poll()}")

        def read_worker(process, deadline):
            while not (root / "worker").exists():
                if process.poll() is not None:
                    raise identity_error(process, "producer-exited")
                if time.monotonic() >= deadline:
                    raise identity_error(process, "publication-timeout")
                if label in ("paused-empty", "paused-third") and not pending_checked:
                    release_publication()
                time.sleep(0.005)
            # A published record is final: inspect one bounded snapshot and
            # reject malformed data, rather than polling until it looks valid.
            with (root / "worker").open("rb") as stream:
                content = stream.read(129)
            fields = content.split()
            if (len(content) > 128 or len(fields) != 3
                    or any(not value.isdigit() or len(value) > 10 for value in fields)):
                raise identity_error(process, "invalid-record", content)
            ids = tuple(map(int, fields))
            if (any(value <= 1 or value > 2147483647 for value in ids)
                    or ids[0] == ids[1] or ids[1] != ids[2] or ids[1] == process.pid):
                raise identity_error(process, "invalid-identity", content)
            try:
                worker_stat = Path(f"/proc/{ids[0]}/stat").read_text().rsplit(") ", 1)[1].split()
                leader_stat = Path(f"/proc/{ids[1]}/stat").read_text().rsplit(") ", 1)[1].split()
            except (FileNotFoundError, ProcessLookupError):
                raise identity_error(process, "identity-disappeared", content) from None
            if (worker_stat[0] in ("Z", "X") or leader_stat[0] in ("Z", "X")
                    or worker_stat[1:4] != [str(ids[1])] * 3
                    or leader_stat[1:4] != [str(process.pid), str(ids[1]), str(ids[2])]):
                raise identity_error(process, "unauthenticated-identity", content)
            return ids, leader_stat[19]

        def release_publication():
            global pending_checked
            if (root / "worker").exists() or observed:
                raise AssertionError(f"{label}: incomplete worker identity was consumed")
            content = (root / "worker-record").read_bytes()
            if label == "paused-empty" and content != b"":
                raise AssertionError("empty preparation barrier was not exercised")
            if label == "paused-third" and len(content.split()) != 3:
                raise AssertionError("partial third field barrier was not exercised")
            pending_checked = True
            os.write(release_write, b"G")

        class ControlledProcess:
            def __init__(self, *arguments, **keywords):
                keywords["pass_fds"] = (release_read,)
                self.process = subprocess.Popen(*arguments, **keywords)
                active.append(self.process)
                self.first_communication = True
                deadline = time.monotonic() + 5
                if label in ("paused-empty", "paused-third", "legacy-empty", "absent"):
                    while not (root / "prepared").exists():
                        if self.process.poll() is not None or time.monotonic() >= deadline:
                            raise identity_error(self.process, "preparation")
                        time.sleep(0.005)
                if label == "legacy-empty":
                    # The original existence-only protocol enters its reader
                    # while write_text's final destination is still empty.
                    old_ids = tuple(map(int, (root / "worker").read_text().split()))
                    try:
                        _ = old_ids[1], old_ids[2]
                    except IndexError:
                        pass
                    else:
                        raise AssertionError("legacy publication race was not exercised")
                observed.append(read_worker(self.process, deadline))
                if at_registration:
                    os.kill(os.getpid(), fatal)

            def communicate(self, timeout):
                first, self.first_communication = self.first_communication, False
                if first and fatal and not at_registration:
                    os.kill(os.getpid(), fatal)
                if not first and fatal:
                    # Cleanup must retain the first signal even if another
                    # fatal signal arrives before its child has been reaped.
                    os.kill(os.getpid(), signal.SIGTERM)
                return self.process.communicate(timeout=timeout)

            def poll(self):
                return self.process.poll()

            def send_signal(self, number):
                return self.process.send_signal(number)

            @property
            def returncode(self):
                return self.process.returncode

        controlled = types.SimpleNamespace(Popen=ControlledProcess, PIPE=subprocess.PIPE,
                                           CompletedProcess=subprocess.CompletedProcess,
                                           TimeoutExpired=subprocess.TimeoutExpired)
        namespace = dict(signal=signal, subprocess=controlled, root=root, sys=sys, time=time)
        exec(implementation, namespace)
        environment = dict(os.environ, ENGINE_SUPERVISION_CASE=str(root),
                           IDENTITY_PUBLICATION_CASE=label,
                           IDENTITY_RELEASE_FD=str(release_read))
        try:
            try:
                namespace["capture_engine"](
                    ["bash", str(engine), str(root), str(worker)], environment,
                    timeout=0.05, grace=2,
                )
            except AssertionError as error:
                expected = ("publication-timeout" if label == "absent" else
                            "producer-exited" if label == "stopped" else
                            "invalid-record" if label in ("empty", "truncated", "extra",
                                                          "non-numeric", "oversized", "legacy-empty") else
                            "invalid-identity" if label in ("zero", "partial-third", "inconsistent") else
                            "unauthenticated-identity" if label == "foreign" else None)
                if expected is None or f"{label}: phase={expected};" not in str(error) or observed:
                    raise
                if not all(item in str(error) for item in ("content=", "fields=", "engine_status=")):
                    raise AssertionError("invalid publication lost its diagnostic context") from error
                continue
            except subprocess.TimeoutExpired as error:
                if fatal:
                    raise AssertionError("signal was replaced by a timeout")
                if error.timeout != 0.05:
                    raise AssertionError("timeout diagnostic reported the polling interval")
            except SystemExit as error:
                if fatal is None or error.code != 128 + fatal:
                    raise AssertionError("capture lost its original signal status") from error
            else:
                raise AssertionError("interrupted qualification was accepted")
            if label in (*invalid_cases, "absent", "stopped"):
                raise AssertionError(f"{label}: invalid or absent publication was accepted")
            if label in ("paused-empty", "paused-third") and not pending_checked:
                raise AssertionError(f"{label}: publication barrier was not exercised")
            expected_signal = int(fatal or signal.SIGTERM)
            evidence = "unknown"
            try:
                with (root / "signal").open("rb") as stream:
                    evidence = "present"
                    # All admitted signals have at most two digits; a third byte rejects any suffix.
                    recorded = stream.read(3)
            except OSError as error:
                recorded = None
                if evidence == "unknown" and isinstance(error, FileNotFoundError):
                    evidence = "absent"
            if recorded != str(expected_signal).encode("ascii"):
                valid = {str(int(n)).encode("ascii"): int(n) for n in signal.valid_signals()}
                recorded_signal = "unavailable" if recorded is None else valid.get(recorded, "invalid")
                engine_status = active[-1].returncode if active else None
                if type(engine_status) is not int or not -signal.NSIG < engine_status <= 255:
                    engine_status = "unknown"
                raise AssertionError(
                    f"capture sent the wrong shutdown signal: case={label} expected={expected_signal} "
                    f"recorded={recorded_signal} evidence={evidence} engine_status={engine_status}")
            for ids, _ in observed:
                if any(Path(f"/proc/{pid}").exists() for pid in set(ids)):
                    raise AssertionError("capture stranded an engine worker or sentinel")
            if (root / "preserve-active-engine").exists():
                raise AssertionError("confirmed shutdown was treated as ambiguous")
        finally:
            cleanup_errors = []
            for process in active:
                # Popen may fail inside the fixture before capture_engine or
                # observed receives an identity. The direct engine still owns
                # authenticated shutdown of its separate worker session.
                for _ in range(2):
                    if process.poll() is None:
                        process.terminate()
                    try:
                        process.communicate(timeout=3)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                else:
                    cleanup_errors.append("engine cleanup did not finish")
            for ids, start_time in observed:
                try:
                    metadata = Path(f"/proc/{ids[1]}/stat").read_text()
                except FileNotFoundError:
                    continue
                fields = metadata.rsplit(") ", 1)[1].split()
                if fields[19] == start_time and fields[2:4] == [str(ids[1])] * 2:
                    try:
                        os.killpg(ids[1], signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            os.close(release_read)
            os.close(release_write)
            deadline = time.monotonic() + 3
            while True:
                try:
                    child, _ = os.waitpid(-1, os.WNOHANG)
                except ChildProcessError:
                    break
                if child == 0:
                    if time.monotonic() >= deadline:
                        cleanup_errors.append("cleanup left a live adopted descendant")
                        break
                    time.sleep(0.005)
            if cleanup_errors:
                raise AssertionError(f"{label}: {'; '.join(cleanup_errors)}")

    print("Worker identity atomic publication, strict records and failed-initialization cleanup passed.")

    root = base / "unconfirmed"
    root.mkdir()
    delivered = []

    class UnresponsiveProcess:
        def __init__(self, *_arguments, **_keywords):
            pass

        def poll(self):
            return None

        def send_signal(self, number):
            delivered.append(number)

        def communicate(self, timeout):
            raise subprocess.TimeoutExpired("inert shutdown fault", timeout)

    controlled.Popen = UnresponsiveProcess
    namespace = dict(signal=signal, subprocess=controlled, root=root, sys=sys, time=time)
    exec(implementation, namespace)
    try:
        namespace["capture_engine"](["inert"], os.environ.copy(), timeout=0, grace=0)
    except subprocess.TimeoutExpired:
        pass
    else:
        raise AssertionError("unconfirmed shutdown became successful qualification")
    if delivered != [signal.SIGTERM, signal.SIGTERM]:
        raise AssertionError("capture skipped the engine's cooperative escalation")
    if not (root / "preserve-active-engine").exists():
        raise AssertionError("unconfirmed engine shutdown lost its preservation marker")
    cleanup = source.split("\ncleanup() {\n", 1)[1].split("\n}\n", 1)[0]
    result = subprocess.run(
        ["bash", "-c", 'set -euo pipefail\nTEST_ROOT=$1\nSERVER_PID=\n'
         + "cleanup() {\n" + cleanup + "\n}\ncleanup\n", "cleanup-fixture", str(root)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3,
    )
    if result.returncode or not (root / "preserve-active-engine").exists():
        raise AssertionError("outer real-tool cleanup removed an unconfirmed engine's state")

    class FailedCaptureProcess(UnresponsiveProcess):
        communications = 0

        def communicate(self, timeout):
            self.communications += 1
            if self.communications == 1:
                raise subprocess.TimeoutExpired(["inert"], timeout, output=b"fixture out", stderr=b"fixture err")
            raise shutdown_fault

    warnings = [
        "Error: engine shutdown observation failed.",
        "Error: engine shutdown remains unconfirmed; retaining its fixtures.",
    ]

    class CaptureDiagnostics:
        def write(self, text):
            if text.strip():
                attempts.append(text.rstrip("\n"))
                if len(attempts) > readable:
                    raise BrokenPipeError("controlled loss of the diagnostic reader")
            return len(text)

    controlled.Popen = FailedCaptureProcess
    for readable in (2, 0, 1):
        root = base / f"capture-error-{readable}"
        root.mkdir()
        shutdown_fault = OSError(24, "controlled capture failure during shutdown")
        attempts = []
        delivered.clear()
        streams = types.SimpleNamespace(stderr=CaptureDiagnostics())
        namespace = dict(signal=signal, subprocess=controlled, root=root, sys=streams, time=time)
        exec(implementation, namespace)
        try:
            namespace["capture_engine"](["inert"], os.environ.copy(), timeout=0, grace=0)
        except subprocess.TimeoutExpired as first:
            if (first.cmd, first.timeout, first.output, first.stderr) != (["inert"], 0, b"fixture out", b"fixture err"):
                raise AssertionError("shutdown capture lost the original timeout or its captured output") from first
            if getattr(first, "__notes__", []) != warnings[readable:]:
                raise AssertionError("undelivered shutdown warnings were not retained") from first
        else:
            raise AssertionError("shutdown capture failure replaced the original timeout")
        if shutdown_fault.__traceback__ is None or delivered != [signal.SIGTERM]:
            raise AssertionError("shutdown capture did not raise the injected descriptor error after TERM")
        if attempts != warnings:
            raise AssertionError("shutdown capture skipped or changed a diagnostic")
        if not (root / "preserve-active-engine").is_file():
            raise AssertionError("shutdown capture failure discarded the live engine's state")

    started_without_preservation = []

    class FailedPreservation:
        def __truediv__(self, name):
            if name != "preserve-active-engine":
                raise AssertionError("unexpected preservation path")
            return self

        def touch(self):
            raise OSError(28, "controlled full filesystem")

    class ObservedLaunch(UnresponsiveProcess):
        def __init__(self, *_arguments, **_keywords):
            started_without_preservation.append(True)

    controlled.Popen = ObservedLaunch
    namespace = dict(signal=signal, subprocess=controlled, root=FailedPreservation(), sys=sys, time=time)
    exec(implementation, namespace)
    try:
        namespace["capture_engine"](["inert"], os.environ.copy(), timeout=0, grace=0)
    except OSError as error:
        if error.errno != 28:
            raise
    else:
        raise AssertionError("qualification accepted unavailable state preservation")
    if started_without_preservation:
        raise AssertionError("engine launched before state preservation was established")

print("Real-tool engine timeout, signal registration and separate-session shutdown passed.")
PY_REAL_SUPERVISION
}

test_real_tool_cifs_qualification_gate() {
    python3 -I -B - "${SCRIPT_DIR}/.." <<'PY_CIFS_QUALIFICATION'
import contextlib
import ctypes
import errno
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import mock

source = (Path(sys.argv[1]) / "tests/real-tools-integration.sh").read_text(encoding="utf-8")
start = source.index("verify_cifs_directory() {\n")
end = source.index("\nmain() {\n", start)
implementation = source[start:end]
body = implementation.split("<<'PY_CIFS_DIRECTORY'\n", 1)[1].split("\nPY_CIFS_DIRECTORY", 1)[0]
compiled = compile(body, "actual-cifs-qualification-probe", "exec")
dependency_start = source.index("for command_name in ")
dependency_end = source.index("\nTEST_ROOT=$(mktemp -d)", dependency_start)
dependencies = source[dependency_start:dependency_end]
for missing in ("aria2c", "yt-dlp"):
    # Exercise the actual early exit without requiring installed media tools.
    probe = '''set -euo pipefail
command() {
    [[ $1 == -v && $2 != "$MISSING_TOOL" ]]
}
''' + dependencies + '\nprintf "unexpected admission\\n"\n'
    result = subprocess.run(["bash", "-s"], input=probe, text=True,
                            env=dict(os.environ, MISSING_TOOL=missing),
                            capture_output=True, timeout=5)
    if (result.returncode != 77 or result.stdout
            or "CIFS qualification: NOT EXECUTED" not in result.stderr
            or f"required command is absent: {missing}" not in result.stderr):
        raise AssertionError("missing tools did not report unexecuted CIFS qualification")
prefix = '''set -euo pipefail
umask 077
SIMULATE_NETWORK=false
NETWORK_DESTINATION=''
NETWORK_DESTINATION_FD=''
NETWORK_MEDIA_FD=''
'''

with tempfile.TemporaryDirectory(prefix="cifs-qualification-gate-") as directory:
    root = Path(directory)

    def run_parser(actual, label, arguments):
        target = root / label / "réseau e\u0301 % $ destination"
        target.mkdir(parents=True)
        sentinel = target / "existing-media"
        sentinel.write_bytes(b"preserve preexisting media\x00")

        def snapshot():
            value = sentinel.stat()
            return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns,
                    value.st_ctime_ns, sentinel.read_bytes(), sorted(target.iterdir()))

        before = snapshot()
        alias = target.parent / "alias"
        alias.symlink_to(target, target_is_directory=True)
        paths = {"TARGET": str(target), "ALIAS": str(alias) + "/"}
        arguments = [paths.get(value, value) for value in arguments]
        result = subprocess.run(["bash", "-s", "--", *arguments],
                                input=prefix + actual + '\nparse_qualification_arguments "$@"\n',
                                capture_output=True, text=True, timeout=5)
        after = snapshot()
        return result, before, after

    def assert_local_refusal(result, before, after):
        if result.returncode != 77 or "CIFS qualification: NOT EXECUTED" not in result.stderr:
            raise AssertionError("local filesystem was accepted as a CIFS qualification")
        if before != after:
            raise AssertionError("non-CIFS refusal mutated the selected destination")
        if "Authorized network qualification" in result.stdout:
            raise AssertionError("rejected local directory was announced as qualified")

    assert_local_refusal(*run_parser(implementation, "local", ['--network-destination', 'TARGET']))

    for label, args, reason in (
        ("empty", ["--network-destination", ""], "requires one nonempty test directory"),
        ("mixed-empty", ["--simulate-network", "--network-destination", ""],
         "requires one nonempty test directory"),
        ("repeated", ["--network-destination", "TARGET", "--network-destination", "TARGET"],
         "requires one nonempty test directory"),
        ("link-slash", ["--network-destination", "ALIAS"], "must be absolute and physical"),
    ):
        result, before, after = run_parser(implementation, label, args)
        if result.returncode != 64 or result.stdout or reason not in result.stderr or before != after:
            raise AssertionError((label, result.returncode, result.stderr))

    # Removing the check must fail this same externally observable oracle. This
    # models the former parser, which accepted a local path and allocated there.
    mutant = "\n".join(line for line in implementation.splitlines()
                       if not line.lstrip().startswith('verify_cifs_directory "'))
    observed = run_parser(mutant, "mutant", ['--network-destination', 'TARGET'])
    if observed[0].returncode != 0 or len(observed[2][-1]) != 2:
        raise AssertionError("gate-deletion mutant did not reproduce local allocation")
    try:
        assert_local_refusal(*observed)
    except AssertionError as error:
        if str(error) != "local filesystem was accepted as a CIFS qualification":
            raise
    else:
        raise AssertionError("CIFS gate deletion escaped the local-filesystem oracle")

    before_create = '        verify_cifs_directory "${NETWORK_DESTINATION}" "${NETWORK_DESTINATION_FD}"\n'
    if implementation.count(before_create) != 2:
        raise AssertionError("CIFS gate no longer surrounds directory allocation")
    late_probe = implementation.replace(before_create, "", 1)
    observed = run_parser(late_probe, "late-probe", ['--network-destination', 'TARGET'])
    if observed[0].returncode != 77 or len(observed[2][-1]) != 2:
        raise AssertionError("late-probe mutant did not allocate before refusal")
    try:
        assert_local_refusal(*observed)
    except AssertionError as error:
        if str(error) != "non-CIFS refusal mutated the selected destination":
            raise
    else:
        raise AssertionError("late CIFS probe escaped the no-mutation oracle")

    for label, suffix, expected in (
        ("mixed-first", ['--simulate-network', '--network-destination', 'TARGET'], 64),
        ("mixed-last", ['--network-destination', 'TARGET', '--simulate-network'], 64),
        ("simulation", ['--simulate-network'], 0),
        ("ordinary", [], 0),
    ):
        result, before, after = run_parser(implementation, label, suffix)
        if result.returncode != expected or before != after:
            raise AssertionError((label, result.returncode, result.stderr))
        if expected == 0 and "CIFS qualification: NOT EXECUTED" not in result.stdout:
            raise AssertionError("local/simulated qualification omitted its real-CIFS exclusion")

    target = root / "descriptor"
    target.mkdir()
    descriptor = os.open(target, os.O_RDONLY | os.O_DIRECTORY)
    try:
        def probe(filesystem=None, failure=None):
            calls = []

            class Fstatfs:
                def __call__(self, fd, buffer):
                    if fd != descriptor:
                        raise AssertionError("probe inspected a pathname instead of its inherited descriptor")
                    calls.append(fd)
                    if failure is not None:
                        ctypes.set_errno(failure)
                        return -1
                    ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ulong))[0] = filesystem
                    return 0

            diagnostic = io.StringIO()
            library = type("Library", (), {"fstatfs": Fstatfs()})()
            with mock.patch.object(ctypes, "CDLL", return_value=library), \
                    mock.patch.object(sys, "argv", ["probe", str(target), str(descriptor)]), \
                    contextlib.redirect_stderr(diagnostic):
                try:
                    exec(compiled, {})
                except SystemExit as error:
                    status = error.code
                else:
                    status = 0
            return status, diagnostic.getvalue(), calls

        for filesystem in (0xff534d42, 0xfe534d42):
            status, diagnostic, calls = probe(filesystem)
            if status or diagnostic or calls != [descriptor]:
                raise AssertionError("controlled CIFS/SMB2 positive probe failed")
        for filesystem in (0xef53, 0x6969, 0x65735546, 0):
            status, diagnostic, calls = probe(filesystem)
            if status != 77 or "NOT EXECUTED" not in diagnostic or calls != [descriptor]:
                raise AssertionError("unqualified filesystem probe was accepted")
        for number in (errno.EIO, errno.ESTALE, errno.ENOTCONN, errno.EACCES):
            status, diagnostic, calls = probe(failure=number)
            if status != 77 or f"errno={number}" not in diagnostic or calls != [descriptor]:
                raise AssertionError("failed filesystem observation was accepted")

        target.rename(root / "old-descriptor")
        target.mkdir()
        status, diagnostic, calls = probe(0xff534d42)
        if status != 77 or "identity changed" not in diagnostic or calls:
            raise AssertionError("replacement directory was accepted through the pinned descriptor")
    finally:
        os.close(descriptor)

    # Exercise the actual main orchestration separately from the syscall probe.
    # Inert media phases make its final revalidation cheap to qualify without
    # a real share; the type/identity/error probes above retain that boundary.
    main_source = source[end:]
    if not main_source.endswith('main "$@"\n'):
        raise AssertionError("real-tool main entry point changed")
    main_stubs = r'''
record_phase() {
    printf '%s\n' "$1" >>"${MAIN_CIFS_TRACE}"
}
cleanup() {
    record_phase cleanup
}
parse_qualification_arguments() {
    NETWORK_DESTINATION=/fixture/authorized-share
    MEDIA_ROOT=/fixture/authorized-share/media
    NETWORK_DESTINATION_FD=44
    NETWORK_MEDIA_FD=45
    record_phase parse
}
prepare_real_tool_fixtures() {
    record_phase prepare
}
test_real_direct_audio_scenarios() {
    record_phase direct
}
test_real_existing_assembled_output() {
    record_phase existing
}
test_real_media_validation_mutations() {
    record_phase mutations
}
test_real_fragment_routing_and_mutations() {
    record_phase fragments
}
test_real_arte_scenarios() {
    record_phase arte
}
test_real_ytdlp_diagnostic_scenarios() {
    record_phase privacy
}
verify_cifs_directory() {
    local role=''
    case $1:$2 in
        /fixture/authorized-share:44) role=parent ;;
        /fixture/authorized-share/media:45) role=child ;;
        *) return 70 ;;
    esac
    record_phase "${role}"
    if [[ ${MAIN_CIFS_FAILURE} == "${role}" ]]; then
        printf 'CIFS qualification: NOT EXECUTED (injected final %s observation).\n' "${role}" >&2
        return 77
    fi
    return 0
}
'''
    phase_prefix = ["parse", "prepare", "direct", "existing", "mutations", "fragments", "arte", "privacy"]

    def run_main(actual, label, failure):
        trace = root / f"main-{label}.trace"
        result = subprocess.run(["bash", "-s"], input=prefix + main_stubs + actual,
                                env=dict(os.environ, MAIN_CIFS_TRACE=str(trace),
                                         MAIN_CIFS_FAILURE=failure),
                                capture_output=True, text=True, timeout=5)
        return result, trace.read_text(encoding="utf-8").splitlines()

    def assert_final_refusal(result, trace, role):
        expected = phase_prefix + (["parent"] if role == "parent" else ["parent", "child"]) + ["cleanup"]
        if (result.returncode != 77 or result.stdout or trace != expected
                or f"injected final {role} observation" not in result.stderr):
            raise AssertionError("failed final CIFS observation was accepted or bypassed")

    positive, trace = run_main(main_source, "positive", "")
    if (positive.returncode or positive.stderr
            or trace != phase_prefix + ["parent", "child", "cleanup"]
            or positive.stdout.count("Real CIFS/SMB2 filesystem qualification passed.") != 1):
        raise AssertionError("valid final CIFS observations did not reach the real verdict")

    for role, call in (
        ("parent", '        verify_cifs_directory "${NETWORK_DESTINATION}" "${NETWORK_DESTINATION_FD}"\n'),
        ("child", '        verify_cifs_directory "${MEDIA_ROOT}" "${NETWORK_MEDIA_FD}"\n'),
    ):
        assert_final_refusal(*run_main(main_source, role, role), role)
        if main_source.count(call) != 1:
            raise AssertionError("expected one final CIFS observation per directory")
        mutated = main_source.replace(call, "", 1)
        observed = run_main(mutated, f"mutant-{role}", role)
        if (observed[0].returncode != 0 or role in observed[1]
                or "Real CIFS/SMB2 filesystem qualification passed." not in observed[0].stdout):
            raise AssertionError("final-gate mutant did not reproduce false qualification")
        try:
            assert_final_refusal(*observed, role)
        except AssertionError as error:
            if str(error) != "failed final CIFS observation was accepted or bypassed":
                raise
        else:
            raise AssertionError("final CIFS observation deletion escaped its refusal oracle")

print("Real-tool CIFS gate: local refusal, controlled type/error probes, identity, final verdict and mutation checks passed; no real CIFS mount tested.")
PY_CIFS_QUALIFICATION
}

test_real_tool_optimization_isolation() {
    python3 -I -B - "${SCRIPT_DIR}/.." <<'PY_REAL_TOOL_OPTIMIZATION'
import os
from pathlib import Path
import subprocess
import sys
import tempfile

source = (Path(sys.argv[1]) / "tests/real-tools-integration.sh").read_text(encoding="utf-8")
opening = "test_real_existing_assembled_output() {\n"
closing = "\nPY_EXISTING_ASSEMBLED\n}"
if source.count(opening) != 1 or source.count(closing) != 1:
    raise AssertionError("unable to extract the actual assembled-output qualification")
start = source.index(opening)
end = source.index(closing, start) + len(closing)
implementation = source[start:end]
isolated_launch = "    python3 -I -B - "
if implementation.count(isolated_launch) != 1:
    raise AssertionError("assembled-output qualification must isolate interpreter options")
mutant = implementation.replace(isolated_launch, "    python3 -B - ", 1)

# The command deliberately violates every repetition guarantee. The first run
# remains valid so only the intended existing-output assertions reject it.
engine_source = '''#!/usr/bin/env bash
set -euo pipefail
[[ ${ASSEMBLED_REAL_YTDLP:?} == /bin/true ]]
[[ ${ASSEMBLED_SEED:?} == "${OPTIMIZATION_TEST_ROOT}/assembled-seed.json" ]]
[[ ${YTDLP_ARIA2_YTDLP_BIN:?} == "${OPTIMIZATION_TEST_ROOT}/assembled-ytdlp" ]]
while (($#)); do
    case $1 in
        --mode) shift 2 ;;
        --output-dir) output=$2; shift 2 ;;
        --result-file) result=$2; shift 2 ;;
        *) shift ;;
    esac
done
final="${output}/"'overwritten $F1_TEMPLATE_SENTINEL.mkv'
printf '%s\\n' "${result}" >"${final}"
# Only repeated publication is faulty. The first media must pass the read check.
chmod 0644 -- "${final}"
printf '%s\\n' "${final}" >"${result}"
printf '%s\\0' repeated-transfer >>"${ARIA2_INVOCATION_LOG:?}"
printf '%s\\n' /audio.m4a /video-only.mp4 >>"${OPTIMIZATION_TEST_ROOT}/http-requests.log"
'''
prefix = '''set -euo pipefail
PROJECT_DIR=$1
TEST_ROOT=$2
MEDIA_ROOT=$3
PORT=12345
SIMULATE_NETWORK=false
# This early-phase oracle starts no HTTP server and never uses its identity.
SERVER_PID=0
'''

with tempfile.TemporaryDirectory(prefix="real-tool-optimization-") as directory:
    root = Path(directory)

    def check(actual, label):
        case = root / label
        case.mkdir()
        project = case / "project"
        (project / "src").mkdir(parents=True)
        media = case / "media"
        media.mkdir()
        # The extracted qualification needs only inert DASH and HLS paths
        # for this deliberately invalid engine.
        dash = case / "web" / "dash"
        dash.mkdir(parents=True)
        for index in (0, 1):
            (dash / f"init-stream{index}.m4s").touch()
            (dash / f"chunk-stream{index}-00001.m4s").touch()
        hls = case / "web" / "hls"
        hls.mkdir(parents=True)
        for index in range(3):
            (hls / f"segment-{index:03d}.ts").touch()
        (project / "src/download-video.sh").write_text(engine_source, encoding="ascii")
        # The unisolated mutant must cross the repeated-output assertions and
        # reach this first encoder. Its fixed failure bounds that proof before
        # later HLS witnesses, whose live-process contract this inert engine
        # cannot satisfy. No real FFmpeg dependency is needed by this oracle.
        binaries = case / "bin"
        binaries.mkdir()
        encoder = binaries / "ffmpeg"
        encoder.write_text('''#!/bin/bash
set -euo pipefail
[[ ${!#} == "${OPTIMIZATION_TEST_ROOT}/media/"* ]] || exit 99
printf 'inert optimization witness\\n' >"${!#}"
printf 'generated\\n' >>"${OPTIMIZATION_TEST_ROOT}/encoder-calls"
printf '%s\\n' 'OPTIMIZATION_ENCODER_REACHED' >&2
exit 86
''', encoding="ascii")
        encoder.chmod(0o700)
        environment = dict(os.environ, PYTHONOPTIMIZE="1",
                           YTDLP_ARIA2_YTDLP_BIN="/bin/true",
                           PATH=f"{binaries}:{os.environ['PATH']}",
                           ARIA2_INVOCATION_LOG=str(case / "aria2-invocations.bin"),
                           OPTIMIZATION_TEST_ROOT=str(case))
        completed = subprocess.run(
            ["bash", "-s", "--", str(project), str(case), str(media)],
            input=prefix + actual + '\ntest_real_existing_assembled_output\n',
            env=environment, capture_output=True, text=True, timeout=5,
        )
        if (completed.returncode != 1 or
                "AssertionError: ('direct-two-streams', 'repeat', 0," not in completed.stderr):
            raise AssertionError(
                f"{label}: optimization bypassed the actual repeated-output checks; "
                f"status={completed.returncode}\n{completed.stdout}{completed.stderr}"
            )
        if "Real direct-two-streams repetition and metadata change preserve" in completed.stdout:
            raise AssertionError("failed repeated-output qualification reported success")
        if (case / "encoder-calls").exists():
            raise AssertionError("isolated oracle reached encoding before rejecting the invalid engine")

    check(implementation, "isolated")
    try:
        check(mutant, "without-isolation")
    except AssertionError as error:
        diagnostic = str(error)
        if ("status=1\nReal direct-two-streams repetition and metadata change preserve" not in diagnostic
                or "OPTIMIZATION_ENCODER_REACHED" not in diagnostic
                or "subprocess.CalledProcessError:" not in diagnostic
                or "returned non-zero exit status 86" not in diagnostic
                or (root / "without-isolation" / "encoder-calls").read_text() != "generated\n"):
            raise AssertionError("isolation negative control failed for an unrelated reason") from error
    else:
        raise AssertionError("optimization regression accepted removal of interpreter isolation")

print("Real-tool assertions resist inherited optimization and reject the unisolated negative control.")
PY_REAL_TOOL_OPTIMIZATION
}

test_mock_child_subreaping() {
    python3 -I - "${SCRIPT_DIR}/mock-integration.sh" <<'PY_MOCK_SUBREAPING'
import ctypes
import errno
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
from unittest import mock

source = Path(sys.argv[1]).read_text(encoding="utf-8")
match = re.search(r"^enable_mock_child_subreaping\(\) \{\n.*?^\}\n", source, re.M | re.S)
assert match is not None, "unable to extract the actual mock subreaper bootstrap"
implementation = match.group()
assert 'exec python3 -I -c ' in implementation
bootstrap = implementation.split("exec python3 -I -c '\n", 1)[1].split("\n' ", 1)[0]

# Neither a failed prctl nor a failed exec may continue with an unprotected
# harness. Exercise the actual bootstrap body without changing the host state.
for prctl_result, exec_error in ((-1, None), (0, OSError(errno.EACCES, "fixture exec"))):
    with mock.patch("ctypes.CDLL") as library, mock.patch("os.execve") as execute, \
            mock.patch.object(sys, "argv", ["-c", "", "/bin/bash", "/fixture"]), \
            mock.patch("signal.signal"), \
            mock.patch("builtins.print"):
        library.return_value.prctl.return_value = prctl_result
        execute.side_effect = exec_error
        try:
            exec(compile(bootstrap, "mock-subreaper-bootstrap", "exec"), {})
        except SystemExit as error:
            assert error.code == 70, error.code
        else:
            raise AssertionError("failed bootstrap continued into the mock suite")
        assert execute.call_count == (prctl_result == 0)

# This parent deliberately leaves adopted zombies unreaped until observations
# finish. The negative control therefore does not depend on the host's PID 1.
libc = ctypes.CDLL(None, use_errno=True)
if libc.prctl(36, 1, 0, 0, 0) != 0:
    raise OSError(ctypes.get_errno(), "unable to enable fixture subreaping")

child_source = r'''
import os
from pathlib import Path
import signal
import sys

root = Path(sys.argv[1])
release = int(sys.argv[2])
child = os.fork()
if child:
    os._exit(0)

def unexpected_signal(number, _frame):
    (root / "unexpected-signal").write_text(str(number), encoding="ascii")
    os._exit(128 + number)

for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
    signal.signal(number, unexpected_signal)
fields = Path("/proc/self/stat").read_text().rsplit(") ", 1)[1].split()
(root / "orphan").write_text(f"{os.getpid()} {fields[19]}\n", encoding="ascii")
os.read(release, 1)
(root / "orphan-released").touch()
os._exit(0)
'''
shell_prefix = '''#!/usr/bin/env bash
set -euo pipefail
PROJECT_DIR=$1
if [[ ! -e ${PROJECT_DIR}/before-pid ]]; then
    printf '%s\\n' "${BASHPID}" >"${PROJECT_DIR}/before-pid"
    if [[ $5 == ignored ]]; then
        trap '' PIPE XFSZ
    else
        trap - PIPE XFSZ
    fi
fi
'''
shell_suffix = r'''
[[ ! ${YTDLP_ARIA2_MOCK_SUBREAPER_PID+x} ]]
[[ $# == 5 && $3 == 'literal % $value with spaces' ]]
trap -p PIPE XFSZ >"${PROJECT_DIR}/after-traps"
IFS= read -r inherited_input
[[ ${inherited_input} == 'original stdin remains readable' ]]
setsid python3 -I "${PROJECT_DIR}/child.py" "${PROJECT_DIR}" "$4" &
leader=$!
wait "${leader}"
printf '%s\n' "${BASHPID}" >"${PROJECT_DIR}/ready"
while [[ ! -e ${PROJECT_DIR}/finish ]]; do
    sleep 0.01
done
exit "$2"
'''

def fields(pid):
    path = Path(f"/proc/{pid}/stat")
    for attempt in range(2):
        try:
            return path.read_text().rsplit(") ", 1)[1].split()
        except FileNotFoundError:
            return None
        except ProcessLookupError:
            # A stale open handle needs a fresh lookup to establish disappearance.
            if attempt:
                raise

def check_fields_reads():
    pid = 42
    path = Path(f"/proc/{pid}/stat")
    row = "42 (fixture child) S 7 42 42"
    parsed = ["S", "7", "42", "42"]
    gone = FileNotFoundError(errno.ENOENT, "absent")
    stale = ProcessLookupError(errno.ESRCH, "stale handle")
    still_stale = ProcessLookupError(errno.ESRCH, "second read")
    denied = PermissionError(errno.EACCES, "denied")
    unreadable = OSError(errno.EIO, "unreadable")
    for reads, expected in (
        ((row,), parsed), ((gone,), None),
        ((stale, gone), None), ((stale, row), parsed),
        ((stale, still_stale), still_stale), ((stale, denied), denied),
        ((stale, unreadable), unreadable), ((denied,), denied),
    ):
        with mock.patch.object(Path, "read_text", autospec=True, side_effect=reads) as reader:
            try:
                observed = fields(pid)
            except OSError as error:
                assert error is expected, (error, expected)
            else:
                assert not isinstance(expected, OSError) and observed == expected, (observed, expected)
            assert reader.call_args_list == [mock.call(path)] * len(reads), reads

check_fields_reads()

def record(path, count):
    try:
        values = path.read_text(encoding="ascii").split()
    except FileNotFoundError:
        return None
    if len(values) != count or not all(value.isdecimal() for value in values):
        return None
    return tuple(map(int, values))

def wait_until(predicate, process, description, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        if process.poll() is not None:
            output, errors = process.communicate(timeout=2)
            raise AssertionError((description, process.returncode, output, errors))
        time.sleep(0.01)
    raise AssertionError(description)

with tempfile.TemporaryDirectory(prefix="mock-subreaper-") as directory:
    root = Path(directory)
    for enabled, status, disposition in (
        (False, 17, "default"), (True, 0, "default"),
        (True, 17, "ignored"), (True, 143, "default"),
    ):
        case = root / f"{enabled}-{status} space %"
        (case / "tests").mkdir(parents=True)
        (case / "child.py").write_text(child_source, encoding="utf-8")
        script = case / "tests/mock-integration.sh"
        launch = 'enable_mock_child_subreaping "$@"\n' if enabled else 'unset YTDLP_ARIA2_MOCK_SUBREAPER_PID\n'
        script.write_text(shell_prefix + implementation + launch + shell_suffix, encoding="utf-8")
        release_read, release_write = os.pipe()
        process = None
        orphan = None
        try:
            environment = dict(os.environ, PYTHONOPTIMIZE="1",
                               YTDLP_ARIA2_MOCK_SUBREAPER_PID=str(os.getpid()))
            process = subprocess.Popen(
                ["bash", str(script), str(case), str(status),
                 "literal % $value with spaces", str(release_read), disposition],
                env=environment, pass_fds=(release_read,),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            os.close(release_read)
            release_read = None
            process.stdin.write(b"original stdin remains readable\n")
            process.stdin.flush()
            wait_until(lambda: record(case / "ready", 1) and record(case / "orphan", 2),
                       process, "fixture did not publish its live orphan")
            orphan, start = record(case / "orphan", 2)
            assert int((case / "before-pid").read_text()) == process.pid
            assert int((case / "ready").read_text()) == process.pid
            assert os.getpgid(process.pid) == os.getpgrp(), "bootstrap changed the harness group"
            expected_traps = "trap -- '' SIGPIPE\ntrap -- '' SIGXFSZ\n" if disposition == "ignored" else ""
            assert (case / "after-traps").read_text() == expected_traps
            expected_parent = process.pid if enabled else os.getpid()
            wait_until(lambda: fields(orphan) is not None and int(fields(orphan)[1]) == expected_parent,
                       process, "orphan did not reach its expected reaper")
            observed = fields(orphan)
            assert observed[0] not in {"Z", "X"} and int(observed[19]) == start
            assert not (case / "unexpected-signal").exists(), "bootstrap signaled a live child"
            os.write(release_write, b"x")
            wait_until(lambda: (case / "orphan-released").exists(), process,
                       "live child did not survive until explicit release")
            if enabled:
                wait_until(lambda: fields(orphan) is None, process,
                           "Bash did not reap its exited orphan")
                orphan = None
            else:
                wait_until(lambda: fields(orphan)[0] == "Z", process,
                           "negative control did not retain the orphan zombie")
                try:
                    wait_until(lambda: fields(orphan) is None, process,
                               "Bash did not reap its exited orphan", seconds=0.2)
                except AssertionError as error:
                    assert str(error) == "Bash did not reap its exited orphan", error
                else:
                    raise AssertionError("negative control unexpectedly reaped its orphan")
                os.waitpid(orphan, 0)
                orphan = None
            assert not (case / "unexpected-signal").exists()
            (case / "finish").touch()
            output, errors = process.communicate(timeout=5)
            assert process.returncode == status, (status, process.returncode, output, errors)
        finally:
            for descriptor in (release_read, release_write):
                if descriptor is not None:
                    os.close(descriptor)
            (case / "finish").touch()
            if process is not None and process.poll() is None:
                try:
                    process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate(timeout=5)
            identity = record(case / "orphan", 2)
            if identity is not None:
                orphan, start = identity
                observed = fields(orphan)
                if (observed is not None and int(observed[1]) == os.getpid()
                        and int(observed[19]) == start):
                    os.kill(orphan, signal.SIGKILL)
                    os.waitpid(orphan, 0)

print("Mock subreaper: non-reaping-parent negative control, same PID, live child, stdin, argv, dispositions, statuses and startup failures passed.")
PY_MOCK_SUBREAPING
}

test_mock_process_scan_contract() {
    python3 -I -B - "${SCRIPT_DIR}/lib/mock-common.sh" <<'PY_PROCESS_SCAN'
import ctypes
import errno
import json
import os
from pathlib import Path
import re
import runpy
import select
import signal
import subprocess
import sys
import tempfile

project = Path(sys.argv[1]).resolve().parents[2]
source = Path(sys.argv[1]).read_text(encoding="utf-8")
match = re.search(r"^find_test_processes\(\) \{\n.*?^\}\n", source, re.M | re.S)
if match is None:
    raise AssertionError("unable to extract actual mock process scanner")
function = match.group()


def scan(token, fixture_project=project, prefix="", *, check=True, fault="", announced=()):
    command = "set -euo pipefail\n" + function + prefix + '''
TEST_ROOT=${YTDLP_ARIA2_MOCK_PROCESS_TOKEN}
PROJECT_DIR=$1
shift
TEST_ANNOUNCED_CONSUMERS=("$@")
find_test_processes
if ((${#TEST_PROCESS_PIDS[@]})); then
    printf '%s\\n' "${TEST_PROCESS_PIDS[@]}"
fi
'''
    result = subprocess.run(["bash", "-c", command, "scan-fixture", str(fixture_project), *map(str, announced)],
                            env=dict(os.environ, MOCK_OBSERVATION_FAULT=fault, YTDLP_ARIA2_MOCK_PROCESS_TOKEN=token),
                            capture_output=True, text=True, timeout=10, check=check)
    # Rescue visits each published identity. Preserve duplicate rows for the caller to reject.
    return result.stdout.splitlines() if check else result


with tempfile.TemporaryDirectory(prefix="mock-process-scan-") as directory:
    root = Path(directory)
    token = str(root / os.fsdecode(b"needle space \xc3\xa9\nend-\xff"))
    fake_project = root / "project"
    (fake_project / "tests").mkdir(parents=True)
    # Inject a native observer refusal at the adapter boundary. Kernel and
    # attribution behavior are exercised separately with the real helper.
    observer_file = str(project / 'tests/process-observer.py')
    (fake_project / "tests/process-observer.py").write_text(f"path = {observer_file!a}\n" + """import importlib.util
import os
import sys

spec = importlib.util.spec_from_file_location('observer', path)
observer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(observer)
copy_diagnostic = observer.copy_diagnostic

class Observer:
    def __init__(self, *args, **kwargs):
        self.samples = 0
        self.refusal = None
        self.fault = os.environ['MOCK_OBSERVATION_FAULT']
    def stat(self, pid):
        return {'start': 1 if self.fault in ('detached', 'veto') and pid == 41 else 777}
    def register_root(self, pid, start): return True
    def register(self, pid, start):
        if self.fault == 'retained' and (pid, start) == (41, 1):
            self.refusal = observer.ObservationError(13, dict(schema=3, complete=True, errno=13,
                operation='environ_open', phase='attribution', source='registered'), origin='native')
            raise self.refusal
        if self.fault in ('detached', 'veto') and (pid, start) == (41, 1):
            return False
        if self.fault == 'rescue' and (pid, start) == (42, 2):
            self.reauthenticated = True
            return True
        raise AssertionError('unexpected marker re-admission')
    def quiescent(self, pid, start):
        if self.fault == 'veto' and (pid, start) == (41, 1):
            self.refusal = PermissionError(13, 'private retained failure')
            raise self.refusal
        if self.fault != 'detached' or (pid, start) != (41, 1):
            raise AssertionError('unexpected quiescence request')
        return self.samples >= 2
    def sample(self):
        self.samples += 1
        if self.fault == 'rescue':
            if not self.reauthenticated:
                raise AssertionError('rescue did not reauthenticate')
            return {'live': {'42': {'start': 2}}}
        if self.fault == 'veto':
            return {'live': {'42': {'start': 2}}}
        if self.fault in ('new-child', 'confirmation'):
            if self.samples == 1:
                return {'live': {'41': {'start': 1}}}
            if self.samples == 3:
                if self.fault == 'confirmation':
                    self.refusal = PermissionError(13, 'private confirmation failure')
                    raise self.refusal
                return {'live': {'42': {'start': 2}}}
            return {'live': {}}
        if self.fault in ('settle', 'second', 'detached'):
            if self.fault == 'second' and self.samples == 2:
                self.refusal = OSError(5, 'private second sample')
                raise self.refusal
            if self.fault == 'detached' or self.samples > 2:
                return {'live': {}}
            return {'live': {str(40 + self.samples): {'start': self.samples}}}
        if self.fault in ('native', 'malformed'):
            detail = dict(schema=3, complete=True, errno=3, operation='inventory',
                          phase='attribution', source='registered', pid=9876, tid=9876,
                          start=4321, task_start=4321)
            if self.fault == 'malformed':
                detail['operation'] = 'private fixture value'
            self.refusal = observer.ObservationError(3, detail, origin='native')
        else:
            self.refusal = OSError(int(self.fault), 'fixture refusal')
        raise self.refusal
    def close(self):
        # Record the very exception the adapter handled on its way to exit 70.
        active = sys.exception()
        caught = active.__context__ if isinstance(active, SystemExit) and active.code == 70 else None
        with open(__file__ + '.samples', 'a', encoding='ascii') as proof:
            if active is None and self.fault in ('settle', 'detached', 'rescue', 'new-child'):
                print(self.samples, 'closed', file=proof)
            elif isinstance(caught, OSError) and caught is self.refusal:
                print(self.samples, type(caught).__name__, caught.errno, file=proof)
            else:
                print('unrelated refusal', file=proof)
        if self.fault == 'native':
            raise OSError(5, 'private secondary error')
""", encoding='utf-8')
    receipt = fake_project / 'tests/process-observer.py.samples'
    expected_samples = []
    for fault, number, name in ((str(errno.EACCES), errno.EACCES, 'PermissionError'),
                                (str(errno.EIO), errno.EIO, 'OSError'),
                                ('native', errno.ESRCH, 'ObservationError'),
                                ('malformed', errno.ESRCH, 'ObservationError')):
        refused = scan(token, fake_project, check=False, fault=fault)
        report = {'stage': 'sample', 'errno': number}
        suffix = 'FAIL: mock process observation is incomplete.\n'
        if fault == 'native':
            report['diagnostic'] = dict(schema=3, complete=True, errno=errno.ESRCH, operation='inventory',
                                        phase='attribution', source='registered')
            suffix += 'FAIL: mock process observer shutdown also failed.\n'
        packet = json.dumps({'mock_scan_failure': report}, separators=(',', ':'))
        if refused.returncode != 70 or refused.stdout or refused.stderr != packet + '\n' + suffix:
            raise AssertionError("unexpected status or diagnostic for the mocked scanner refusal")
        expected_samples.append(f'1 {name} {number}')
        if not receipt.is_file() or receipt.read_text(encoding='ascii').splitlines() != expected_samples:
            raise AssertionError("scanner did not handle the requested sample exception exactly once")

    # A new descendant can replace the first. A refused later sample must
    # keep the last positive identities for rescue, never for a verdict.
    settle = "set -euo pipefail\n" + function + '''
PROJECT_DIR=$1
TEST_PROCESS_PIDS=()
TEST_PROCESS_IDENTITIES=()
TEST_RESCUE_IDENTITIES=()
if [[ $2 == retained || $2 == detached || $2 == veto ]]; then
    TEST_PROCESS_PIDS=(41)
    TEST_PROCESS_IDENTITIES=(41:1)
fi
status=0
if [[ $2 == rescue ]]; then
    TEST_RESCUE_IDENTITIES=(42:2)
    find_test_processes || status=$?
else
    find_test_processes --settle || status=$?
fi
printf '%s\\n' "$status" "${TEST_PROCESS_PIDS[*]}" "${TEST_PROCESS_IDENTITIES[*]}" "${TEST_RESCUE_IDENTITIES[*]}"
'''
    for mode, proof, rows, failure in (
            ('settle', '4 closed', ['0', '', '', ''], None),
            ('detached', '3 closed', ['0', '', '', ''], None),
            ('new-child', '5 closed', ['0', '', '', ''], None),
            ('veto', '1 PermissionError 13', ['70', '41', '41:1', '42:2'], {'stage': 'retained', 'errno': 13}),
            ('rescue', '1 closed', ['0', '42', '42:2', ''], None),
            ('confirmation', '3 PermissionError 13', ['70', '', '', '41:1'], {'stage': 'sample', 'errno': 13}),
            ('second', '2 OSError 5', ['70', '', '', '41:1'], {'stage': 'sample', 'errno': 5}),
            ('retained', '0 ObservationError 13', ['70', '41', '41:1', ''],
             dict(stage='retained', errno=13, diagnostic=dict(schema=3, complete=True, errno=13,
                  operation='environ_open', phase='attribution', source='registered')))):
        result = subprocess.run(["bash", "-c", settle, "settle", str(fake_project), mode],
                                env=dict(os.environ, MOCK_OBSERVATION_FAULT=mode, YTDLP_ARIA2_MOCK_PROCESS_TOKEN=token),
                                capture_output=True, text=True, timeout=5, check=True)
        expected_samples.append(proof)
        diagnostic = '' if failure is None else (
            json.dumps({'mock_scan_failure': failure}, separators=(',', ':')) +
            '\nFAIL: mock process observation is incomplete.\n')
        if (result.stdout.splitlines() != rows or result.stderr != diagnostic
                or receipt.read_text(encoding='ascii').splitlines() != expected_samples):
            raise AssertionError(f"incorrect bounded observation or rescue for {mode}")

    # Substitute only the observer's stdout protocol. A malformed record
    # anywhere in that stream must leave both prior identity arrays intact.
    registry = "set -euo pipefail\n" + function + '''
PROJECT_DIR=$1
TEST_PROCESS_PIDS=(41 42)
TEST_PROCESS_IDENTITIES=(41:401 42:402)
TEST_ANNOUNCED_CONSUMERS=()
python3() { printf '%s\\n' "$MOCK_REGISTRY_OUTPUT"; }
status=0
find_test_processes || status=$?
printf '%s\\n' "$status" "${TEST_PROCESS_PIDS[*]}" "${TEST_PROCESS_IDENTITIES[*]}"
'''
    for wire, expected in (
            ("broken\n51 501", (70, "41 42", "41:401 42:402")),
            ("51 501\nbroken", (70, "41 42", "41:401 42:402")),
            ("51 501\n52 502", (0, "51 52", "51:501 52:502")),
            ("", (0, "", ""))):
        result = subprocess.run(["bash", "-c", registry, "registry", str(project)],
                                env=dict(os.environ, YTDLP_ARIA2_MOCK_PROCESS_TOKEN=token, MOCK_REGISTRY_OUTPUT=wire),
                                capture_output=True, text=True, timeout=5, check=True)
        if result.stdout.splitlines() != [str(expected[0]), *expected[1:]] or result.stderr:
            raise AssertionError("mock scanner published an incomplete process registry")

    environment = dict(os.environ, YTDLP_ARIA2_MOCK_PROCESS_TOKEN=token)
    children = []
    try:
        # The token is deliberately absent from argv, including after exec.
        child = subprocess.Popen(["sleep", "60"], env=dict(environment, YTDLP_QUALIFICATION_EXTERNAL='1'))
        children.append(child)
        foreign = subprocess.Popen(["sleep", "60"])
        children.append(foreign)
        for value in (token + 'suffix', 'prefix' + token, ''):
            children.append(subprocess.Popen(["sleep", "60"],
                            env=dict(environment, YTDLP_ARIA2_MOCK_PROCESS_TOKEN=value)))
        announced = tuple(p.pid for p in children)
        if scan(token + 'foreign', announced=announced):
            raise AssertionError("foreign process was selected")
        if scan(token, announced=announced) != [str(child.pid)]:
            raise AssertionError("expected exactly one PID for the argv-free live witness")
        if child.poll() is not None or foreign.poll() is not None:
            raise AssertionError("the observation-only scanner signaled a witness")
    finally:
        for process in children:
            process.terminate()
        for process in children:
            process.wait(timeout=5)
    if scan(token):
        raise AssertionError("reaped witness remained in the scan")

    # Only this childless subreaper may signal or collect the adopted witness.
    helpers = runpy.run_path(str(project / "tests/process-observer.py"))
    runner = helpers["isolated_runner_process"]
    cleanup = helpers["runner_fixture_cleanup"]
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "unable to enable fixture subreaping")
    try:
        # Publish only after exec. The launcher must exit before checking adoption.
        launcher = '''import subprocess
child = subprocess.Popen(['/usr/bin/sleep', '60'], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print(child.pid, flush=True)
'''
        with runner([sys.executable, "-I", "-B", "-c", launcher], env=environment, text=True) as parent:
            output, diagnostic = parent.communicate(timeout=5)
            if parent.returncode != 0 or diagnostic:
                raise AssertionError("orphan launcher failed")
            orphan = int(output)
            if orphan <= 0 or os.waitid(os.P_PID, orphan, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
                raise AssertionError("orphan was not adopted alive")
            if os.getsid(orphan) != orphan:
                raise AssertionError("orphan did not create its own session")
            if not Path(f"/proc/{orphan}/exe").samefile("/usr/bin/sleep"):
                raise AssertionError("orphan did not execute sleep")
            if scan(token, announced=(orphan,)) != [str(orphan)]:
                raise AssertionError("expected exactly one PID for the exec/new-session orphan")

            handle = os.pidfd_open(orphan)
            try:
                ready = select.poll()
                ready.register(handle, select.POLLIN)
                signal.pidfd_send_signal(handle, signal.SIGTERM)
                if not ready.poll(2000):
                    raise TimeoutError("orphan did not stop after TERM")
                status = os.waitid(os.P_PIDFD, handle, os.WEXITED | os.WNOHANG)
                if status is None or status.si_code != os.CLD_KILLED or status.si_status != signal.SIGTERM:
                    raise AssertionError("unexpected orphan exit status")
            finally:
                with cleanup():
                    os.close(handle)
    finally:
        with cleanup():
            if libc.prctl(36, 0, 0, 0, 0) != 0:
                raise OSError(ctypes.get_errno(), "unable to disable fixture subreaping")
print("Mock process scan: exact inherited token, unknown observations, disappearance, foreign processes and exec/session orphan passed.")
PY_PROCESS_SCAN
}

test_mock_group_dispatch() {
    python3 -I -B - "${SCRIPT_DIR}" <<'PY_MOCK_DISPATCH'
from collections import Counter
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

if (bash_path := shutil.which("bash")) is None:
    print("TEST ERROR: Bash is unavailable for mock group dispatch.", file=sys.stderr)
    raise SystemExit(2)
bash = bash_path
tests = Path(sys.argv[1])
source = (tests / "mock-integration.sh").read_text(encoding="utf-8")
libraries = ["fixtures", "common", "engine", "gui", "signals", "runtime"]
core = ["cleanup_owner_guard", "engine_log_retention", "engine_audio_downloads",
        "engine_video_downloads", "engine_failure_paths"]
hls = ["engine_youtube_hls"]
staging = ["active_staging_inventory", "engine_private_staging"]
composition = "engine_internal_record_cleanup"
network = ["locale_contracts", "engine_network_destination", "engine_network_failures",
           "engine_network_publication_failures",
           "engine_network_signals", "engine_network_cleanup_boundaries"]
progress = ["gui_aria_progress", "gui_profiles", "gui_progress_completion", "gui_arte_selection"]
state = ["fixture-safety", "gui_url_redaction_cases", "gui_live_log_retention_unconfirmed_shutdown",
         "gui_cleanup_unconfirmed_shutdown", "gui_config_recovery",
         "gui_settings_signal_cleanup", "gui_file_selection", "gui_prune_metadata",
         "gui_diagnostic_logs", "gui_state_initialization", "gui_input_validation"]
signals = ["process-supervision", "signal_unbound_directory_registration",
           "signal_private_media_registration", "signal_cli_lost_group_leader",
           "signal_transport_preserves_active_input", "signal_cli_download",
           "signal_cli_aria2_diagnostic", "signal_cleanup_requires_quiescence",
           "signal_private_record_registration", "signal_cli_leader_exit_descendant",
           "signal_cli_worker_registration", "signal_cli_runtime_preparation",
           "pre_env_observer_controls", "signal_cli_pre_env_registration",
           "signal_registration_handoff", "signal_cli_foreground_group_registration",
           "signal_cli_pgid_discovery_race", "signal_cli_ffmpeg", "signal_gui_session",
           "signal_gui_blocked_entry", "signal_gui_zenity_diagnostic_cleanup",
           "signal_gui_worker_registration", "signal_gui_group_identity_after_leader_exit",
           "signal_gui_untrusted_group_presence", "signal_gui_foreground_group_registration",
           "signal_gui_blocked_progress", "signal_gui_cancellation",
           "signal_gui_startup_error", "signal_zenity_status"]
runtime = ["managed_runtime_attestation", "runtime_version_formats",
           "runtime_worker_failure", "runtime_version_overflow", "runtime_media_validation",
           "runtime_dependencies", "runtime_progress_errors", "runtime_missing_zenity"]
groups = {
    "engine-core": core, "engine-hls": hls, "engine-staging": staging + [composition],
    "engine-network": network, "gui-progress": progress, "gui-state": state,
    "signals": signals, "runtime-compat": [runtime[i] for i in (0, 1, 3, 5)],
    "runtime-validation": [runtime[i] for i in (2, 4, 6, 7)],
}
expected_all = core + hls + staging + network + progress + state + signals + runtime
assert len(expected_all) == len(set(expected_all)) == 66
assert source.endswith('main "$@"\n')
# The actual entry point still parses options, bootstraps its subreaper,
# creates fixtures and initializes/cleans their environment. Replace only
# scenario bodies at its final call site, preserving every dispatch function.
record = r'''
mock_dispatch_record() {
    [[ -n ${TEST_ROOT} && ${TEST_ROOT%/*} == "${MOCK_DISPATCH_PARENT}" &&
       ${TEST_ROOT##*/} == tmp.* && ${TEST_ROOT} -ef /proc/self/fd/${TEST_ROOT_FD} &&
       ${HOME} == "${TEST_ROOT}/home" && -d ${HOME} &&
       ${TEST_OWNER_BASHPID} == "${BASHPID}" &&
       -x ${MANAGED_ENGINE_UNDER_TEST} && -x ${MOCK_BIN}/zenity &&
       -x ${MOCK_NO_DENO_BIN}/yt-dlp && ! -e ${MOCK_NO_DENO_BIN}/deno &&
       ! -L ${TEST_ROOT} ]] || return 90
    printf '%s\n' "$1" >>"${MOCK_DISPATCH_LOG}"
    if [[ ${MOCK_DISPATCH_FAIL_PHASE:-} == "$1" ]]; then
        if [[ -n ${MOCK_DISPATCH_FAIL_SIGNAL:-} ]]; then
            kill -"${MOCK_DISPATCH_FAIL_SIGNAL}" "${BASHPID}"
        fi
        return 23
    fi
}
'''
stubs = ''.join(f'test_mock_{name}() {{ mock_dispatch_record {name}; }}\n'
                for name in expected_all if name not in ("process-supervision", "fixture-safety"))
stubs += f'mock_engine_internal_record_cleanup() {{ mock_dispatch_record {composition}; }}\n'
# Keep every case on admitted disk even if the outer TMPDIR is memory-backed.
# The probe selects the fixture location. The expected child paths are fixed below.
leaf = f"yt-dlp-aria2-downloader-{os.geteuid()}"
cache = tempfile.gettempdir()
probe = subprocess.run(
    [sys.executable, "-IB", str(tests.parent / "src/private-aria2-plan.py"), "private-root", "--disk"],
    env=dict(os.environ, HOME="", XDG_CACHE_HOME=cache),
    check=True, capture_output=True, timeout=10,
)
parent = Path(os.fsdecode(probe.stdout.removesuffix(b"\n")))
if (probe.stdout != os.fsencode(parent) + b"\n"
        or parent not in (Path(cache) / leaf, Path("/var/tmp") / leaf)):
    raise AssertionError("unexpected dispatch fixture parent")
with tempfile.TemporaryDirectory(prefix="mock-dispatch-", dir=parent) as directory:
    root = Path(directory)
    project = root / "project"
    library_root = project / "tests/lib"
    library_root.mkdir(parents=True)
    (project / "src").mkdir()
    for name in ("download-video.sh", "private-aria2-plan.py", "private-process-supervisor.py", "private-process-signals.sh"):
        shutil.copy2(tests.parent / "src" / name, project / "src" / name)
    for name in ("assert.sh", "test-runner.sh"):
        shutil.copy2(tests / "lib" / name, library_root / name)
    for name in ("process-observer.py", "observer_build.py"):
        shutil.copy2(tests / name, project / "tests" / name)
    crate = "process-observer-rs"
    (project / "tests" / crate).mkdir()
    for name in ("Cargo.toml", "Cargo.lock"):
        shutil.copy2(tests / crate / name, project / "tests" / crate / name)
    shutil.copytree(tests / crate / "src", project / "tests" / crate / "src")
    for name in libraries:
        shutil.copy2(tests / f"lib/mock-{name}.sh", library_root / f"mock-{name}.sh")
    specimen = project / "tests/mock-integration.sh"
    specimen.write_text(source[:-len('main "$@"\n')] + record + stubs + 'main "$@"\n')
    (project / "tests/process-supervision-integration.py").write_text(
        'import os\nwith open(os.environ["MOCK_DISPATCH_LOG"], "a") as log:\n'
        '    log.write("process-supervision\\n")\n')
    (project / "tests/fixture-safety-integration.py").write_text(
        'import os\nwith open(os.environ["MOCK_DISPATCH_LOG"], "a") as log:\n'
        '    log.write("fixture-safety\\n")\n')
    assert not (project / ".git").exists()
    # Library loading itself must leave the caller's process-wide state alone.
    load = r'''
set -euo pipefail
umask 027
trap ':' HUP INT TERM
before_options=${SHELLOPTS}
before_shopt=${BASHOPTS}
before_traps=$(trap -p)
before_umask=$(umask)
before_directory=$PWD
before_path=$PATH
before_home=$HOME
readonly PROJECT_DIR="caller project"
export OUTPUT_DIR="caller output"
TEST_PROCESS_PIDS=(first second)
before_globals=$(declare -p PROJECT_DIR OUTPUT_DIR TEST_PROCESS_PIDS)
unset MANAGED_ENGINE_DIR
load_mock_libraries() {
    for library in "$@"; do source "${library}"; done
    [[ $(declare -p PROJECT_DIR OUTPUT_DIR TEST_PROCESS_PIDS) == "${before_globals}" &&
       ! ${MANAGED_ENGINE_DIR+x} ]]
}
load_mock_libraries "$@"
[[ ${SHELLOPTS} == "${before_options}" && ${BASHOPTS} == "${before_shopt}" &&
   $(trap -p) == "${before_traps}" &&
   $(umask) == "${before_umask}" && ${PWD} == "${before_directory}" &&
   ${PATH} == "${before_path}" && ${HOME} == "${before_home}" ]]
'''
    subprocess.run([bash, "-c", load, "library-state",
                    *(str(library_root / f"mock-{name}.sh") for name in libraries)],
                   check=True, capture_output=True, timeout=5)
    sequence = 0

    def check_dispatch_cleanup(case, expected_parent, expected_log):
        """Require one empty private parent only for retention-capable groups."""
        allowed = {expected_log} if expected_log is not None else set()
        if expected_parent != case:
            info = expected_parent.lstat()
            if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700
                    or info.st_uid != os.geteuid() or any(expected_parent.iterdir())):
                raise AssertionError("invalid or nonempty private dispatch parent")
            allowed.add(expected_parent)
        if set(case.iterdir()) != allowed:
            raise AssertionError("mock dispatch did not clean its private fixture")

    def run(arguments, expected, status=0, *, disk=False, error=None, **extra):
        global sequence
        sequence += 1
        case = root / str(sequence)
        case.mkdir(mode=0o700)
        original = case.lstat()
        log = case / "phases"
        expected_parent = case / leaf if disk else case
        environment = dict(os.environ, TMPDIR=str(case), MOCK_DISPATCH_LOG=str(log),
                           MOCK_DISPATCH_PARENT=str(expected_parent), **extra)
        result = subprocess.run([bash, str(specimen), *arguments], env=environment,
                                capture_output=True, text=True, check=False, timeout=10)
        current = case.lstat()
        if not stat.S_ISDIR(current.st_mode) or not os.path.samestat(original, current):
            raise AssertionError("mock dispatch case was replaced")
        if log.is_symlink() or (log.exists() and not log.is_file()):
            raise AssertionError("invalid dispatch phase log")
        actual = log.read_text(encoding="ascii").splitlines() if log.exists() else []
        if result.returncode != status or actual != expected:
            raise AssertionError((arguments, result.returncode, status, actual, expected, result.stderr))
        if error is not None and (result.stdout or result.stderr != f"TEST ERROR: {error}\n"):
            raise AssertionError((arguments, result.stdout, result.stderr))
        if status and "integration group passed" in result.stdout:
            raise AssertionError("failed mock dispatch announced success")
        check_dispatch_cleanup(case, expected_parent, log if expected else None)
        return actual

    run([], expected_all, disk=True)
    run(["--group", "all"], expected_all, disk=True)
    union = []
    for group, phases in groups.items():
        disk_group = group == "engine-network"
        union.extend(run(["--group", group], phases, disk=disk_group))
        failing = next(name for name in phases if name not in ("process-supervision", "fixture-safety"))
        run(["--group", group], phases[:phases.index(failing) + 1], 23,
            disk=disk_group, MOCK_DISPATCH_FAIL_PHASE=failing)
    assert Counter(union) == Counter(expected_all + [composition])
    run(["--group=engine"], core + hls + staging + network, disk=True)
    timeout_error = "MOCK_GUI_SCENARIO_TIMEOUT_SECONDS must be an integer between 1 and 120."
    run(["--group", "locale"], [], 2, error=timeout_error, LC_ALL="C", MOCK_GUI_SCENARIO_TIMEOUT_SECONDS="١")
    locale_command = shutil.which("locale")
    if (locale_command is not None
            and "fr_FR.utf8" in subprocess.check_output([locale_command, "-a"], text=True).splitlines()):
        run(["--group", "locale"], [], 2, error=timeout_error,
            LC_ALL="fr_FR.utf8", MOCK_GUI_SCENARIO_TIMEOUT_SECONDS="١")
    else:
        print("SKIP: French collation unavailable for the mock timeout admission.")
    run(["--group", "locale"], ["locale_contracts"])
    run(["--group", "locale"], ["locale_contracts"], 23, MOCK_DISPATCH_FAIL_PHASE="locale_contracts")
    run(["--group", "gui"], progress + state)
    run(["--group", "runtime"], runtime)
    run(["--group", "stress-signals"], signals + ["engine_network_signals", "runtime_progress_errors"])
    for arguments in (["--group"], ["engine"], ["--group", "unknown"], ["--group", ""]):
        run(arguments, [], 2)
    for arguments in (
            ["--list-groups", "--unknown"], ["--unknown", "--list-groups"],
            ["--group", "engine", "--list-groups"], ["--list-groups", "--group", "engine"],
            ["--group=engine", "--group=gui"], ["--group", "engine", "--group", "engine"],
            ["--list-groups", "--list-groups"], ["--help", "--group=gui"], ["--group=gui", "-h"]):
        run(arguments, [], 2, error="specify one mock group or a single informational option.")
    for arguments in (["--help"], ["-h"], ["--list-groups"]):
        run(arguments, [])
    for signal_name, status in (("HUP", 129), ("INT", 130), ("TERM", 143)):
        run(["--group", "engine-core"], core[:1], status,
            MOCK_DISPATCH_FAIL_PHASE=core[0], MOCK_DISPATCH_FAIL_SIGNAL=signal_name)

print(f"Mock dispatch: {len(expected_all) - 2} directly routed scenario functions plus process supervision and fixture safety, isolated crash/cleanup composition, group/aggregate order, failures, signals, library state and Git-free entry point passed.")
PY_MOCK_DISPATCH
}

test_private_plan_dispatch() {
    python3 -I -B - "${SCRIPT_DIR}" <<'PY_PLAN_DISPATCH'
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

tests = Path(sys.argv[1])
suite = tests / "private-aria2-plan-integration.sh"
source = suite.read_text(encoding="utf-8")
declared = re.findall(r"^(test_[a-z0-9_]+)\(\) \{$", source, re.MULTILINE)
assert len(declared) == len(set(declared)) == 26
entry = 'main "$@"\n'
assert source.endswith(entry)
# Keep the real parser, dispatch and cleanup. Record every scenario, including
# the Python suite, without repeating a single integration fixture.
stubs = r'''
mktemp() {
    printf 'workspace\n' >&2
    command mktemp "$@"
}
plan_step() {
    printf '%s\n' "$1"
    if [[ $1 == "${PLAN_FAIL}" ]]; then
        # A conditional call would suppress errexit inside a scenario.
        (exit 23)
        printf 'continued after failure\n'
    fi
}
python3() {
    [[ $# == 3 && $1 == -I && $2 == -B && $3 == "${SCRIPT_DIR}/coordination-integration.py" ]] || exit 91
    plan_step coordination
}
'''
stubs += "".join(f"{name}() {{ plan_step {name}; }}\n" for name in declared)

with tempfile.TemporaryDirectory(prefix="plan-dispatch-") as directory:
    root = Path(directory)
    (root / "tests/lib").mkdir(parents=True)
    (root / "src").mkdir()
    (root / "src/private-aria2-plan.py").touch()
    shutil.copyfile(tests / "lib/assert.sh", root / "tests/lib/assert.sh")
    specimen = root / "tests" / suite.name
    specimen.write_text(source.removesuffix(entry) + stubs + entry, encoding="utf-8")
    tmp = root / "tmp"
    tmp.mkdir()

    def run(*args, status=0, fail=""):
        result = subprocess.run(["bash", str(specimen), *args], timeout=8, capture_output=True,
                                env=dict(os.environ, TMPDIR=str(tmp), PLAN_FAIL=fail))
        assert result.returncode == status and not any(tmp.iterdir()), (args, result)
        if status == 64:
            assert b"Usage:" in result.stderr and b"workspace\n" not in result.stderr, result
        else:
            assert result.stderr == (b"" if args == ("--list",) else b"workspace\n"), result
        return result.stdout

    listing = run("--list")
    names = listing.decode("ascii").splitlines()
    assert sorted(names) == sorted(declared), names
    assert listing == "".join(f"{name}\n" for name in names).encode("ascii")
    order = names[:5] + ["coordination"] + names[5:]
    full = "".join(f"{step}\n" for step in order).encode("ascii")
    assert run() == full + b"Private aria2 plan integration tests passed.\n"
    for name in names:
        assert run("--case", name) == f"{name}\nPrivate aria2 plan scenario passed: {name}\n".encode("ascii"), name
    for args in (("--case",), ("--list", names[0]), ("--case", names[0], names[1]), (names[0],)):
        assert run(*args, status=64) == b"", args
    for invalid in ("", "test_error", "coordination", "test_unknown", "test_*", names[0].upper()):
        assert run("--case", invalid, status=64) == b"", invalid
    first = names[0]
    for args in ((), ("--case", first)):
        assert run(*args, status=23, fail=first) == f"{first}\n".encode("ascii"), args
    assert run(status=23, fail="coordination") == b"".join(full.splitlines(True)[:6])
PY_PLAN_DISPATCH
}

test_runtime_hardening_group_dispatch() {
    python3 -I -B - "${SCRIPT_DIR}" <<'PY_HARDENING_DISPATCH'
from collections import Counter
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

if (bash_path := shutil.which("bash")) is None:
    print("TEST ERROR: Bash is unavailable for runtime group dispatch.", file=sys.stderr)
    raise SystemExit(2)
bash = bash_path
tests = Path(sys.argv[1])
source = (tests / "runtime-manager-hardening-integration.sh").read_text()
initial = [
    "test_runtime_setting_bounds", "test_runtime_command_and_lock_errors",
    "test_runtime_lock_verification",
    "test_xdg_data_home_hardening", "test_probe_shell_options",
    "test_bounded_runtime_probes",
    "test_deno_version_bounds", "test_invalid_runtime_path",
    "test_mismatched_ytdlp_candidate", "test_mismatched_deno_candidate",
    "test_release_location_and_archive_hardening", "test_symlinked_managed_data_root",
    "test_missing_empty_gpg_capture", "test_signature_failure_bootstrap",
    "test_fresh_runtime_bootstrap", "test_no_network_require",
]
admission = ["test_exact_active_runtime_admission", "test_deno_checksum_before_extraction"]
rollback = ["test_runtime_link_exact_targets", "test_rollback_candidate_admission"]
recovery = ["test_structurally_missing_active_recovery", "test_missing_old_activation_journal"]
invalid_active = ["test_invalid_active_runtime_recovery"]
identity = ["test_cached_runtime_file_identity"]
transactions = ["test_runtime_updates", "test_repeated_rollbacks",
                "test_invalid_rollback_targets", "test_activation_journal_recovery",
                "test_runtime_lock_hardening"]
expected_all = (initial + admission + rollback + recovery + invalid_active
                + transactions[:1] + identity + transactions[1:])
groups = {"validation": initial + admission + invalid_active,
          "rollback-admission": rollback, "recovery": recovery,
          "cache-identity": identity, "transactions": transactions}
assert len(expected_all) == len(set(expected_all)) == 29
assert source.endswith('main "$@"\n')
# Replace only test bodies at the final call site. Execute the real argument
# parser, private initialization, dispatch and cleanup, with inert phases.
# All three initializers remain real; their HOME_DIR never comes from a stub.
record = r'''
hardening_dispatch_record() {
    [[ -n ${TEST_ROOT} && ${TEST_ROOT} == "${TMPDIR}/"tmp.* &&
       ${HOME_DIR} == "${TEST_ROOT}/home" && -d ${HOME_DIR} &&
       ! -L ${TEST_ROOT} && ! -L ${HOME_DIR} ]] || return 90
    printf '%s\n' "$1" >>"${HARDENING_DISPATCH_LOG}"
    if [[ $1 == test_no_network_require ]]; then
        mkdir -p -- "${HOME_DIR}/.config/yt-dlp"
        printf '%s\n' '--update' >"${HOME_DIR}/.config/yt-dlp/config"
    fi
    case $1 in
        test_exact_active_runtime_admission | test_runtime_link_exact_targets | \
        test_rollback_candidate_admission | \
        test_structurally_missing_active_recovery | test_cached_runtime_file_identity | \
        test_runtime_updates)
            [[ $(<"${HOME_DIR}/.config/yt-dlp/config") == --update ]] || return 91
            ;;
    esac
    if [[ $1 == test_runtime_updates ]]; then
        [[ $(readlink "${ytdlp_root}/current") == 2026.06.09 &&
           $(readlink "${ytdlp_root}/previous") == 2026.03.17 &&
           $(readlink "${deno_root}/current") == 2.8.0 &&
           $(readlink "${deno_root}/previous") == 2.7.0 ]] || return 92
    fi
    if [[ ${HARDENING_FAIL_PHASE:-} == "$1" ]]; then
        if [[ -n ${HARDENING_FAIL_SIGNAL:-} ]]; then
            kill -"${HARDENING_FAIL_SIGNAL}" "${BASHPID}"
        fi
        return "${HARDENING_FAIL_STATUS:-23}"
    fi
}
'''
stubs = "".join(f"{name}() {{ hardening_dispatch_record {name}; }}\n"
                for name in expected_all)
with tempfile.TemporaryDirectory(prefix="hardening-dispatch-") as directory:
    root = Path(directory)
    project = root / "project"
    (project / "tests/lib").mkdir(parents=True)
    shutil.copyfile(tests / "lib/assert.sh", project / "tests/lib/assert.sh")
    shutil.copyfile(tests / "lib/mock-common.sh", project / "tests/lib/mock-common.sh")
    specimen = project / "tests/runtime-manager-hardening-integration.sh"
    specimen.write_text(source[:-len('main "$@"\n')] + record + stubs + 'main "$@"\n')
    sequence = 0

    def run(arguments, expected, status=0, **extra):
        global sequence
        sequence += 1
        case = root / str(sequence)
        case.mkdir()
        log = case / "phases"
        environment = dict(os.environ, TMPDIR=str(case), HARDENING_DISPATCH_LOG=str(log), **extra)
        result = subprocess.run([bash, str(specimen), *arguments], env=environment,
                                capture_output=True, text=True, check=False, timeout=8)
        actual = log.read_text().splitlines() if log.exists() else []
        if result.returncode != status or actual != expected:
            raise AssertionError((arguments, result.returncode, status, actual, expected, result.stderr))
        if status and "integration passed" in result.stdout:
            raise AssertionError("failed dispatch announced success")
        if any(path.is_dir() for path in case.iterdir()):
            raise AssertionError("dispatch failed to clean its private fixture")
        return actual

    run([], expected_all)
    run(["--group", "all"], expected_all)
    union = []
    for group, phases in groups.items():
        union.extend(run(["--group", group], phases))
        run(["--group", group], phases[:1], 23, HARDENING_FAIL_PHASE=phases[0])
    assert Counter(union) == Counter(expected_all)
    for arguments in (["--group"], ["validation"], ["--group", "unknown"],
                      ["--group", ""], ["--group", "validation", "extra"]):
        run(arguments, [], 64)
    for signal_name, status in (("HUP", 129), ("INT", 130), ("TERM", 143)):
        run(["--group", "transactions"], transactions[:1], status,
            HARDENING_FAIL_PHASE=transactions[0], HARDENING_FAIL_SIGNAL=signal_name)

    # Exercise the actual workflow body with an inert timeout executable. Its
    # entire ordered group set must run even when an earlier group fails.
    workflow = (tests.parent / ".github/workflows/stress.yml").read_text()
    anchor = "      - name: Qualify runtime-manager transactions and contention\n"
    assert workflow.count(anchor) == 1
    block = workflow.split(anchor)[1].split("        run: |\n", 1)[1]
    lines = []
    for line in block.splitlines():
        if line and not line.startswith("          "):
            break
        lines.append(line[10:] if line else "")
    workflow_script = root / "stress-body.sh"
    workflow_script.write_text("\n".join(lines) + "\n")
    binaries = root / "bin"
    binaries.mkdir()
    runuser = binaries / "runuser"
    runuser.write_text('#!/bin/sh\n'
                       'test "$1 $2 $3 $4" = "-u qualification -- timeout" || exit 98\n'
                       'export HARDENING_DISPATCH_USER=$2\nshift 3\nexec "$@"\n')
    runuser.chmod(0o700)
    timeout = binaries / "timeout"
    timeout.write_text('''#!/bin/bash
set -euo pipefail
[[ ${HARDENING_DISPATCH_USER:-} == qualification && $# == 7 && $1 == --signal=TERM && $2 == --kill-after=10s && $3 == 2m &&
   $4 == bash && $5 == ./tests/runtime-manager-hardening-integration.sh &&
   $6 == --group && ${RUNTIME_HARDENING_ROLLBACK_RUNS} == 10 &&
   ${RUNTIME_HARDENING_CONTENTION_RUNS} == 10 ]] || exit 99
printf '%s\\n' "$7" >>"${HARDENING_DISPATCH_LOG}"
case "${HARDENING_WORKFLOW_MODE}:$7" in
    first:validation) exit 23 ;;
    first:transactions) exit 29 ;;
    timeout:rollback-admission) exit 124 ;;
    late:transactions) exit 17 ;;
esac
''')
    timeout.chmod(0o700)
    for mode, expected_status in (("pass", 0), ("first", 23), ("timeout", 124), ("late", 17)):
        log = root / ("stress-" + mode)
        environment = dict(os.environ, PATH=f"{binaries}:{os.environ['PATH']}",
                           HARDENING_DISPATCH_LOG=str(log), HARDENING_WORKFLOW_MODE=mode, HARDENING_DISPATCH_USER="",
                           RUNTIME_HARDENING_ROLLBACK_RUNS="10", RUNTIME_HARDENING_CONTENTION_RUNS="10")
        result = subprocess.run([bash, str(workflow_script)], env=environment,
                                capture_output=True, text=True, check=False, timeout=8)
        if result.returncode != expected_status or log.read_text().splitlines() != list(groups):
            raise AssertionError((mode, result.returncode, result.stdout, result.stderr))
print("Hardening groups: exact all/partition, private fixtures, hostile config, statuses and stress bounds passed.")
PY_HARDENING_DISPATCH
}

# The status comes from manifest order. The completion timestamps must
# independently prove that the other failure finished first.
assert_manifest_failure_order() {
    (($# == 5)) || test_error 'Expected phase and two task/status pairs in manifest order.'
    local phase=$1 primary=$2 primary_status=$3 secondary=$4 secondary_status=$5
    local LC_ALL=C line stamp primary_ms='' secondary_ms=''

    while IFS= read -r line; do
        [[ ${line} == "Runner event: phase=${phase} task="*" event=complete"* ]] || continue
        [[ ${line} =~ ^Runner\ event:\ phase=[^[:space:]]+\ task=([^[:space:]]+)\ event=complete\ monotonic_ms=(0|[1-9][0-9]{0,18})\ status=([0-9]+)$ ]] \
            || fail 'Malformed completion event in the manifest fixture.'
        printf -v stamp '%d' "${BASH_REMATCH[2]}" 2>/dev/null \
            || fail 'Out-of-range completion time in the manifest fixture.'
        case ${BASH_REMATCH[1]} in
            "${primary}")
                [[ -z ${primary_ms} && ${BASH_REMATCH[3]} == "${primary_status}" ]] \
                    || fail "Unexpected or duplicate completion for ${primary}."
                primary_ms=${stamp}
                ;;
            "${secondary}")
                [[ -z ${secondary_ms} && ${BASH_REMATCH[3]} == "${secondary_status}" ]] \
                    || fail "Unexpected or duplicate completion for ${secondary}."
                secondary_ms=${stamp}
                ;;
            *) ;;
        esac
    done <<<"${ASSERT_OUTPUT}"
    [[ -n ${primary_ms} && -n ${secondary_ms} ]] \
        || fail "Missing completion for ${primary} or ${secondary}."
    ((secondary_ms < primary_ms)) \
        || fail "${secondary} did not finish before ${primary} by monotonic time."
}

test_run_all_manifest_execution() {
    local manifest_root="${TEST_RUNNER_LOG_DIR}/run-all-manifest"
    local mock_bin="${manifest_root}/bin"
    local failure_root="${manifest_root}/ordered-failures"
    local invocation_root=''
    local profile=''
    local jobs=''
    local real_bash=''
    local output_line=''
    local -a launch_ids=()
    local -a static_starts=()
    local output_line_number=0
    local private_report_order=0
    local previous_report_order=0

    real_bash=$(command -v -- bash) \
        || fail 'run-all manifest test could not resolve Bash'
    mkdir -p -- "${mock_bin}"
    # The runner token ends in :slot:sequence. Wait for the peer's nonempty
    # completion record in this invocation, independently of collection order.
    cat >"${mock_bin}/wait-completion" <<'EOF_MANIFEST_WAIT'
#!/bin/bash
set -euo pipefail

root=${YTDLP_ARIA2_TEST_RUNNER_CHILD_TOKEN%:*:*}
for attempt in {1..500}; do
    [[ -s ${root}/$1.completed ]] && exit 0
    sleep 0.01
done
exit 72
EOF_MANIFEST_WAIT
    cat >"${mock_bin}/bash" <<'EOF_MANIFEST_BASH'
#!/bin/bash
set -euo pipefail

: "${RUN_ALL_MANIFEST_LOG_DIR:?}"
record=$(mktemp \
    --tmpdir="${RUN_ALL_MANIFEST_LOG_DIR}" \
    'bash.XXXXXXXX.bin')
printf '%s\0' "$@" >"${record}"
if [[ ${RUN_ALL_MANIFEST_FAILURE_MODE:-} == ordered ]]; then
    case " $* " in
        *test-runner-integration.sh*)
            /bin/bash "${0%/*}/wait-completion" runtime-manager
            exit 17
            ;;
        *' ./tests/runtime-manager-integration.sh '*)
            exit 23
            ;;
    esac
fi
if [[ ${RUN_ALL_MANIFEST_FAILURE_MODE:-} == full-priority ]]; then
    case " $* " in
        *test-runner-integration.sh*)
            : >"${RUN_ALL_MANIFEST_LOG_DIR}/runner-ready"
            for attempt in {1..500}; do
                [[ -e ${RUN_ALL_MANIFEST_LOG_DIR}/private-ready ]] && break
                sleep 0.01
            done
            [[ -e ${RUN_ALL_MANIFEST_LOG_DIR}/private-ready ]] || exit 70
            /bin/bash "${0%/*}/wait-completion" private-aria2-plan
            exit 17
            ;;
        *private-aria2-plan-integration.sh*)
            for attempt in {1..500}; do
                [[ -e ${RUN_ALL_MANIFEST_LOG_DIR}/runner-ready ]] && break
                sleep 0.01
            done
            [[ -e ${RUN_ALL_MANIFEST_LOG_DIR}/runner-ready ]] || exit 71
            : >"${RUN_ALL_MANIFEST_LOG_DIR}/private-ready"
            exit 23
            ;;
    esac
fi
EOF_MANIFEST_BASH
    cat >"${mock_bin}/shellcheck" <<'EOF_MANIFEST_SHELLCHECK'
#!/bin/bash
set -euo pipefail

if [[ ${1:-} == --version ]]; then
    printf '%s\n' 'ShellCheck - synthetic manifest fixture' 'version: 0.10.0'
    exit 0
fi
: "${RUN_ALL_MANIFEST_LOG_DIR:?}"
record=$(mktemp \
    --tmpdir="${RUN_ALL_MANIFEST_LOG_DIR}" \
    'shellcheck.XXXXXXXX.bin')
printf '%s\0' "$@" >"${record}"
EOF_MANIFEST_SHELLCHECK
    cat >"${mock_bin}/python3" <<'EOF_MANIFEST_PYTHON'
#!/bin/bash
set -euo pipefail

# Keep the Python session supervisor real; only scheduled suite entry points
# are inert, just like the Bash suite commands above.
if [[ ${1:-} == -B && ${2:-} == ./tests/*-integration.py ]]; then
    : "${RUN_ALL_MANIFEST_LOG_DIR:?}"
    record=$(mktemp --tmpdir="${RUN_ALL_MANIFEST_LOG_DIR}" 'python.XXXXXXXX.bin')
    printf '%s\0' "$@" >"${record}"
    if [[ ${RUN_ALL_MANIFEST_FAILURE_MODE:-} == python-ordered ]]; then
        case $2 in
            ./tests/shfmt-version-handoff-integration.py)
                # CI validation starts first with four workers but comes later
                # than this task in the manifest (index 9 versus 2).
                /bin/bash "${0%/*}/wait-completion" static-9
                exit 19
                ;;
            ./tests/ci-validation-integration.py) exit 29 ;;
        esac
    fi
    exit 0
fi
exec /usr/bin/python3 "$@"
EOF_MANIFEST_PYTHON
    chmod 0755 -- "${mock_bin}/bash" "${mock_bin}/shellcheck" "${mock_bin}/python3"

    for profile in fast full static-failure; do
        for jobs in 1 4; do
            # The inverse completion fixture requires concurrent workers.
            if [[ ${profile} == static-failure && ${jobs} == 1 ]]; then
                continue
            fi
            invocation_root="${manifest_root}/${profile}-${jobs}"
            mkdir -p -- "${invocation_root}"
            if [[ ${profile} == static-failure ]]; then
                assert_status 19 \
                    'run-all preserves Python manifest failure order and the static barrier' \
                    env \
                    PATH="${mock_bin}:/usr/bin:/bin" \
                    RUN_ALL_MANIFEST_LOG_DIR="${invocation_root}" \
                    RUN_ALL_MANIFEST_FAILURE_MODE=python-ordered \
                    "${real_bash}" "${SCRIPT_DIR}/run-all.sh" \
                    --fast --jobs "${jobs}"
                assert_manifest_failure_order static shfmt-version-handoff 19 ci-validation 29
                assert_text_not_contains "${ASSERT_OUTPUT}" 'Starting: Runtime-manager integration' \
                    'failed Python validation prevents the integration phase'
                assert_text_not_contains "${ASSERT_OUTPUT}" 'Runner event: phase=integration ' \
                    'failed Python validation emitted an integration event'
            else
                assert_status 0 "run-all executes the exact ${profile} manifest" \
                    env \
                    PATH="${mock_bin}:/usr/bin:/bin" \
                    RUN_ALL_MANIFEST_LOG_DIR="${invocation_root}" \
                    RUN_ALL_MANIFEST_FAILURE_MODE= \
                    "${real_bash}" "${SCRIPT_DIR}/run-all.sh" \
                    "--${profile}" --jobs "${jobs}"
            fi

            if [[ ${profile} == full && ${jobs} == 4 ]]; then
                launch_ids=()
                static_starts=()
                output_line_number=0
                private_report_order=0
                previous_report_order=0
                while IFS= read -r output_line; do
                    output_line_number=$((output_line_number + 1))
                    if [[ ${output_line} =~ ^Runner\ event:\ phase=static\ task=([^[:space:]]+)\ event=start\  ]]; then
                        static_starts+=("${BASH_REMATCH[1]}")
                    fi
                    if [[ ${output_line} =~ ^Runner\ event:\ phase=integration\ task=([^[:space:]]+)\ event=start\  ]]; then
                        launch_ids+=("${BASH_REMATCH[1]}")
                    fi
                    if [[ ${output_line} == '=== Private aria2 plan integration ===' ]]; then
                        private_report_order=${output_line_number}
                    elif [[ ${output_line} == '=== Mock runtime/media validation integration ===' ]]; then
                        previous_report_order=${output_line_number}
                    fi
                done <<<"${ASSERT_OUTPUT}"
                [[ ${static_starts[0]:-} == shfmt &&
                    ${static_starts[1]:-} == static &&
                    ${static_starts[2]:-} == shellcheck-tests &&
                    ${static_starts[3]:-} == ci-validation &&
                    ${static_starts[4]:-} == zenity-autonomous ]] \
                    || fail 'four workers did not prioritize the long static checks'
                [[ ${launch_ids[0]:-} == mock-signals &&
                    ${launch_ids[1]:-} == test-runner &&
                    ${launch_ids[2]:-} == runtime-manager-hardening &&
                    ${launch_ids[3]:-} == private-aria2-plan ]] \
                    || fail 'full four-worker launch priority did not start private aria2 plan in the first wave'
                ((previous_report_order > 0 && private_report_order > previous_report_order)) \
                    || fail 'full suite report order no longer follows the canonical manifest'
            fi

            python3 -I -B - \
                "${profile}" "${invocation_root}" -- \
                "${ALL_SHELL_FILES[@]}" <<'PY_MANIFEST'
import collections
import pathlib
import sys

profile = sys.argv[1]
root = pathlib.Path(sys.argv[2])
if sys.argv[3] != "--":
    raise AssertionError("missing shell-inventory separator")
expected_shell_files = sys.argv[4:]

static_bash_commands = [
    ("--", "./scripts/check-shell-format.sh"),
    ("--", "./test-static.sh", "--source-only"),
]
full_suite_commands = [
    ("--", "./tests/mock-integration.sh", "--group", "signals"),
    ("--", "./tests/test-runner-integration.sh"),
    ("--", "./tests/runtime-manager-hardening-integration.sh", "--group", "validation"),
    ("--", "./tests/runtime-manager-hardening-integration.sh", "--group", "rollback-admission"),
    ("--", "./tests/runtime-manager-hardening-integration.sh", "--group", "recovery"),
    ("--", "./tests/runtime-manager-hardening-integration.sh", "--group", "cache-identity"),
    ("--", "./tests/runtime-manager-hardening-integration.sh", "--group", "transactions"),
    ("--", "./tests/mock-integration.sh", "--group", "engine-core"),
    ("--", "./tests/progress-monitor-integration.sh"),
    ("--", "./tests/run-all-signal-integration.sh"),
    ("--", "./tests/runtime-manager-integration.sh"),
    ("--", "./tests/mock-integration.sh", "--group", "engine-hls"),
    ("--", "./tests/mock-integration.sh", "--group", "engine-staging"),
    ("--", "./tests/mock-integration.sh", "--group", "engine-network"),
    ("--", "./tests/mock-integration.sh", "--group", "gui-state"),
    ("--", "./tests/mock-integration.sh", "--group", "gui-progress"),
    ("--", "./tests/mock-integration.sh", "--group", "runtime-compat"),
    ("--", "./tests/mock-integration.sh", "--group", "runtime-validation"),
    ("--", "./tests/private-aria2-plan-integration.sh"),
    ("--", "./tests/aria2-auth-headers-integration.sh"),
    ("--", "./tests/install-fedora-authentication-integration.sh"),
    ("--", "./tests/ffmpeg-progress-integration.sh"),
    ("--", "./tests/installer-integration.sh"),
    ("--", "./tests/package-user-cleanup-integration.sh"),
    ("--", "./tests/packaging-integration.sh"),
]
fast_suite_commands = [
    ("--", "./tests/mock-integration.sh", "--group", "engine-network"),    ("--", "./tests/test-runner-integration.sh"),
    ("--", "./tests/runtime-manager-integration.sh"),
    ("--", "./tests/private-aria2-plan-integration.sh"),
    ("--", "./tests/progress-monitor-integration.sh"),
    ("--", "./tests/ffmpeg-progress-integration.sh"),
    ("--", "./tests/installer-integration.sh"),
    ("--", "./tests/install-fedora-authentication-integration.sh"),
    ("--", "./tests/packaging-integration.sh"),
    ("--", "./tests/package-user-cleanup-integration.sh"),
]


def read_record(path: pathlib.Path) -> tuple[str, ...]:
    payload = path.read_bytes()
    if not payload.endswith(b"\0"):
        raise AssertionError(f"unterminated argv record: {path.name}")
    return tuple(
        field.decode("utf-8", errors="strict")
        for field in payload[:-1].split(b"\0")
    )


actual_bash = collections.Counter(
    read_record(path) for path in root.glob("bash.*.bin")
)
expected_suites = {
    "fast": fast_suite_commands,
    "full": full_suite_commands,
    "static-failure": [],
}[profile]
expected_bash = collections.Counter(static_bash_commands + expected_suites)
if actual_bash != expected_bash:
    raise AssertionError(
        f"{profile} Bash manifest mismatch: "
        f"actual={actual_bash!r} expected={expected_bash!r}"
    )

expected_python = collections.Counter(
    ("-B", f"./tests/{name}-integration.py")
    for name in ("shfmt-version-handoff", "release-docs", "push-version",
                 "ci-validation", "source-archive", "shfmt-bootstrap", "zenity-autonomous", "art-tracks", "art-subtitle", "art-media")
)
actual_python = collections.Counter(
    read_record(path) for path in root.glob("python.*.bin")
)
if actual_python != expected_python:
    raise AssertionError(
        f"{profile} Python manifest mismatch: "
        f"actual={actual_python!r} expected={expected_python!r}"
    )

shellcheck_records = [
    read_record(path) for path in root.glob("shellcheck.*.bin")
]
if len(shellcheck_records) != 4:
    raise AssertionError(
        f"expected four ShellCheck inventories, got {len(shellcheck_records)}"
    )
actual_shell_files = []
for record in shellcheck_records:
    if record[:4] != ("-x", "-o", "all", "--"):
        raise AssertionError(f"invalid ShellCheck argv: {record!r}")
    actual_shell_files.extend(record[4:])
if collections.Counter(actual_shell_files) != collections.Counter(
    expected_shell_files
):
    raise AssertionError("ShellCheck inventories omit or duplicate shell files")
if len(actual_shell_files) != len(set(actual_shell_files)):
    raise AssertionError("ShellCheck inventories overlap")
PY_MANIFEST
        done
    done

    mkdir -p -- "${failure_root}"
    assert_status 17 \
        'run-all preserves the first manifest failure after inverse completion' \
        env \
        PATH="${mock_bin}:/usr/bin:/bin" \
        RUN_ALL_MANIFEST_LOG_DIR="${failure_root}" \
        RUN_ALL_MANIFEST_FAILURE_MODE=ordered \
        "${real_bash}" "${SCRIPT_DIR}/run-all.sh" \
        --fast --jobs 4

    assert_manifest_failure_order integration test-runner 17 runtime-manager 23

    assert_status 17 \
        'run-all preserves canonical full-manifest failure order after priority completion' \
        env \
        PATH="${mock_bin}:/usr/bin:/bin" \
        RUN_ALL_MANIFEST_LOG_DIR="${failure_root}" \
        RUN_ALL_MANIFEST_FAILURE_MODE=full-priority \
        "${real_bash}" "${SCRIPT_DIR}/run-all.sh" \
        --full --jobs 4
    assert_manifest_failure_order integration test-runner 17 private-aria2-plan 23
}

test_doctor_private_path_contract() {
    python3 -I -B - "${SCRIPT_DIR}/run-all.sh" <<'PY_DOCTOR_PRIVATE_PATH_TEST'
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

runner = Path(sys.argv[1])
source = runner.read_text()
match = re.search(r"<<'PY_DOCTOR_PRIVATE_TEMP'\n(.*?)\nPY_DOCTOR_PRIVATE_TEMP\n", source, re.S)
assert match is not None, 'missing actual private-path doctor probe'
probe = match[1]
helper = runner.parent.parent / 'src/private-aria2-plan.py'
# Only ownership observations are modeled; real descriptor traversal, modes,
# symlink refusal and the production helper predicates remain under test.
# A fixed effective UID keeps these oracles independent of the runner's UID.
driver = r"""
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

probe, helper, raw_path, fixture, scenario = json.loads(sys.argv[1])
real_fstat = os.fstat
fixture = Path(fixture)
private = fixture / 'parent' / 'private'

def observed_fstat(descriptor):
    metadata = list(real_fstat(descriptor))
    path = Path(os.readlink(f'/proc/self/fd/{descriptor}'))
    metadata[4] = 41001 if path.is_relative_to(fixture) else 0
    metadata[5] = 51002
    if path == fixture / 'parent':
        if scenario == 'root-parent':
            metadata[4] = 0
        elif scenario == 'foreign-parent':
            metadata[4] = 41002
        elif scenario == 'remapped-parent':
            metadata[4] = 65534
        elif scenario == 'unreadable':
            raise PermissionError('private-exception-sentinel')
    if path == private:
        if scenario == 'foreign-leaf':
            metadata[4] = 41002
        elif scenario == 'root-leaf':
            metadata[4] = 0
    return os.stat_result(metadata)

sys.argv = ['-', helper, raw_path]
with patch.object(os, 'geteuid', return_value=41001), patch.object(os, 'fstat', observed_fstat):
    exec(compile(probe, '<actual doctor private-path probe>', 'exec'))
"""
with tempfile.TemporaryDirectory(prefix='doctor-private-contract-') as temporary:
    fixture = Path(temporary)
    parent = fixture / 'parent'
    parent.mkdir(mode=0o700)
    private = parent / 'private'
    private.mkdir(mode=0o700)
    link = fixture / 'link'
    link.symlink_to(parent, target_is_directory=True)
    cases = (
        ('compatible', private, 0o700, 0o700, ''),
        ('root-parent', private, 0o755, 0o700, ''),
        ('sticky-parent', private, 0o1777, 0o700, ''),
        ('foreign-parent', private, 0o700, 0o700, 'untrusted-owner'),
        ('remapped-parent', private, 0o1777, 0o700, 'untrusted-owner'),
        ('unsafe-parent', private, 0o777, 0o700, 'unsafe-parent-mode'),
        ('group-writable-parent', private, 0o770, 0o700, 'unsafe-parent-mode'),
        ('unsafe-leaf', private, 0o700, 0o755, 'unsafe-private-directory'),
        ('foreign-leaf', private, 0o700, 0o700, 'untrusted-owner'),
        ('root-leaf', private, 0o700, 0o700, 'unsafe-private-directory'),
        ('symlink', link / 'private', 0o700, 0o700, 'unreadable-or-symlink-path'),
        ('unreadable', private, 0o700, 0o700, 'unreadable-or-symlink-path'),
    )
    for scenario, path, parent_mode, leaf_mode, reason in cases:
        parent.chmod(parent_mode)
        private.chmod(leaf_mode)
        payload = json.dumps([probe, str(helper), str(path), str(fixture), scenario])
        result = subprocess.run([sys.executable, '-I', '-B', '-c', driver, payload],
                                capture_output=True, text=True, timeout=5)
        assert result.returncode == (1 if reason else 0), (scenario, result.returncode, result.stderr)
        assert result.stdout.strip() == reason, (scenario, result.stdout)
        assert not result.stderr, (scenario, result.stderr)
        assert 'private-exception-sentinel' not in result.stdout
        assert parent.stat().st_mode & 0o7777 == parent_mode
        assert private.stat().st_mode & 0o7777 == leaf_mode
    assert sorted(item.name for item in fixture.iterdir()) == ['link', 'parent']
    assert list(private.iterdir()) == [], 'read-only path probe created state'
print('Doctor private-path ownership, modes, symlinks and refusal diagnostics passed.')
PY_DOCTOR_PRIVATE_PATH_TEST
}

test_doctor_optimization_isolation() {
    python3 -I -B - "${SCRIPT_DIR}/test-runner-integration.sh" <<'PY_DOCTOR_OPTIMIZATION'
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

source = Path(sys.argv[1]).read_text()
match = re.search(r'if ! (python3 [^\n]+) <<\x27PY_READY_DOCTOR\x27\n(.*?)\nPY_READY_DOCTOR\n[ \t]+then\n',
                  source, flags=re.S)
if match is None:
    raise AssertionError("cannot locate the actual doctor readiness oracle")
flags = shlex.split(match[1].split('"${doctor_output}"', 1)[0])[1:]
# Read the actual exception class and its single string argument in the child.
# Python's human-readable traceback allows newlines inside exception messages.
exception_probe = """import sys
def record_error(kind, error, traceback):
    if kind is AssertionError and len(error.args) == 1 and type(error.args[0]) is str:
        print(ascii(error.args[0]), file=sys.stderr)
    else:
        print("unexpected exception", file=sys.stderr)
sys.excepthook = record_error
"""
# Both valid counts and deliberately malformed JSON numbers reach the oracle.
required: dict[str, int | float] = {"failed": 0}
report = {"schema_version": 1, "ready": True, "required": required,
          "checks": [{"id": name, "status": "pass"} for name in
                     ("private-temp", "external-https", "shfmt-cache",
                      "shfmt-ready", "repository-state")]}
report["checks"].append({"id": "loopback-bind", "level": "required", "status": "pass"})
report["checks"].append({"id": "python-version", "level": "required", "status": "pass",
                         "detail": "3.15.0+fixture"})
# Keep both optimization controls and vary only one JSON field per malformed report.
for optimize in ("1", "2"):
    for ready, version, failed, expected_error in (
        (True, 1, 0, None),
        (False, 1, 0, "invalid doctor ready"),
        (True, True, 0, "invalid doctor schema_version"),
        (True, 1.0, 0, "invalid doctor schema_version"),
        (True, 1, False, "invalid doctor required.failed"),
        (True, 1, 0.0, "invalid doctor required.failed"),
    ):
        report["ready"] = ready
        report["schema_version"] = version
        required["failed"] = failed
        result = subprocess.run([sys.executable, *flags, json.dumps(report)], input=exception_probe + match[2],
                                text=True, capture_output=True, timeout=5,
                                env=os.environ | {"PYTHONOPTIMIZE": optimize})
        if expected_error is None:
            if result.returncode:
                raise AssertionError("the unmodified doctor positive control failed")
        elif result.returncode != 1 or result.stderr != ascii(expected_error) + "\n":
            raise AssertionError("the doctor readiness oracle did not reject the malformed report as expected")
PY_DOCTOR_OPTIMIZATION
}

test_run_all_doctor_contract() {
    # Only the explicit probe cases may select an injection or write a receipt.
    local -x DOCTOR_MOCK_VERSION='' DOCTOR_VERSION_RECEIPT=''
    local -x DOCTOR_MOCK_LOOPBACK='' DOCTOR_LOOPBACK_RECEIPT=''
    local -x DOCTOR_MOCK_ARIA2_MODE='' DOCTOR_BOUND_RECEIPT=''
    local doctor_mock_bin="${TEST_RUNNER_LOG_DIR}/doctor-bin"
    local offline_shfmt_root="${TEST_RUNNER_LOG_DIR}/offline-shfmt-cache"
    local project_dir=${SCRIPT_DIR%/*}
    local doctor_output=''
    local doctor_format=''
    local private_probe_result=''
    local -a doctor_format_arguments=()
    local project_has_git_metadata=false
    local aria2_probe_mode='' expected_signal='' signal_receipt=''
    local command_name=''
    local command_path=''
    local managed_shfmt=''
    local managed_shfmt_version_dir=''
    local managed_shfmt_root=''
    local real_aria2=''
    local real_git=''
    local real_python=''
    local run_all="${SCRIPT_DIR}/run-all.sh"
    local -a doctor_required_commands=(
        aria2c
        awk
        bash
        cargo
        cargo-clippy
        cat
        cc
        chmod
        cmp
        cp
        date
        desktop-file-validate
        diff
        dirname
        env
        find
        flock
        grep
        head
        install
        ln
        mkdir
        mktemp
        mv
        ps
        readlink
        realpath
        rm
        rmdir
        rpm
        rustc
        rustfmt
        sed
        setsid
        sha256sum
        shellcheck
        sleep
        sort
        stat
        stdbuf
        tail
        timeout
        touch
        tr
        uname
        wc
    )

    real_python=$(command -v -- python3) \
        || fail 'doctor test could not resolve the real python3 interpreter'
    real_aria2=$(command -v -- aria2c) \
        || fail 'doctor test could not resolve the real aria2c executable'
    if [[ -e ${SCRIPT_DIR}/../.git || -L ${SCRIPT_DIR}/../.git ]]; then
        project_has_git_metadata=true
        real_git=$(command -v -- git) \
            || fail 'doctor test could not resolve the real git executable'
    fi
    managed_shfmt=$(bash -- \
        "${SCRIPT_DIR}/../scripts/dev-tools/ensure-shfmt.sh") \
        || fail 'doctor test could not resolve the managed shfmt executable'
    managed_shfmt_version_dir=${managed_shfmt%/*}
    managed_shfmt_root=${managed_shfmt_version_dir%/*}
    [[ ${managed_shfmt_root} == /* ]] \
        || fail 'doctor test resolved a non-absolute shfmt cache root'

    mkdir -p -- "${doctor_mock_bin}"
    cat >"${doctor_mock_bin}/aria2c" <<'EOF_MOCK_ARIA2'
#!/usr/bin/env bash
set -euo pipefail

case ${DOCTOR_MOCK_ARIA2_MODE:-normal} in
    control)
        printf 'aria2 version \001control é中\n'
        ;;
    malformed)
        printf 'aria2 version \377malformed\n'
        ;;
    partial-character)
        # A partial scalar at the capture boundary exercises the byte contract
        # without requiring an oversized producer to win a pipe-close race.
        printf '%4095s\303' ''
        ;;
    flood)
        [[ $# == 1 && $1 == --version ]] || exit 64
        trap 'printf "%s\n" PIPE >>"${DOCTOR_BOUND_RECEIPT:?}"; exit 141' PIPE
        while :; do
            printf '%4096s' ''
        done
        ;;
    stall)
        [[ $# == 1 && $1 == --version ]] || exit 64
        # A foreground sleep can defer Bash's trap until after the kill grace.
        # Keep the wait and its first TERM receipt in the same process.
        [[ -p ${DOCTOR_BOUND_RECEIPT:?}.fifo ]] || exit 70
        trap 'trap "" TERM; printf "%s\n" TERM >>"${DOCTOR_BOUND_RECEIPT}"; exit 143' TERM
        IFS= read -r -t 30 _ <>"${DOCTOR_BOUND_RECEIPT}.fifo"
        exit 70
        ;;
    normal)
        exec "${DOCTOR_REAL_ARIA2:?}" "$@"
        ;;
    *)
        exit 64
        ;;
esac
EOF_MOCK_ARIA2
    cat >"${doctor_mock_bin}/curl" <<'EOF_MOCK_CURL'
#!/usr/bin/env bash
exit "${DOCTOR_MOCK_CURL_STATUS:-0}"
EOF_MOCK_CURL
    cat >"${doctor_mock_bin}/git" <<'EOF_MOCK_GIT'
#!/usr/bin/env bash
if [[ ${DOCTOR_MOCK_GIT_STATUS:-0} != 0 ]]; then
    exit "${DOCTOR_MOCK_GIT_STATUS}"
fi
if [[ -n ${DOCTOR_EXPECTED_SAFE_DIRECTORY:-} ]]; then
    safe_directory_found=false
    for argument in "$@"; do
        if [[ ${argument} == "safe.directory=${DOCTOR_EXPECTED_SAFE_DIRECTORY}" ]]; then
            safe_directory_found=true
            break
        fi
    done
    [[ ${safe_directory_found} == true ]] || exit 78
fi
exec "${DOCTOR_REAL_GIT:?}" "$@"
EOF_MOCK_GIT
    cat >"${doctor_mock_bin}/python3" <<'EOF_MOCK_PYTHON'
#!/usr/bin/env bash
if [[ $# == 2 && $1 == -c && $2 == *'platform.python_version()'* && -n ${DOCTOR_MOCK_VERSION:-} ]]; then
    # Run the original one-line probe with only its two version inputs replaced.
    status=0
    "${DOCTOR_REAL_PYTHON:?}" -I -B -c '
import os
from unittest.mock import patch

version = os.environ["DOCTOR_MOCK_VERSION"]
with (
    patch("platform.python_version", return_value=version + "+fixture"),
    patch("sys.version_info", (*map(int, version.split(".")), "final", 0)),
):
    '"$2" || status=$?
    printf '%d\n' "${status}" >>"${DOCTOR_VERSION_RECEIPT:?}" || exit 74
    exit "${status}"
fi
if [[ $# == 2 && $1 == -c && $2 == *'import socket;'* ]]; then
    [[ -n ${DOCTOR_MOCK_LOOPBACK:-} ]] || exit 0
    # Exercise the actual probe, replacing only bind so no port is reserved.
    status=0
    "${DOCTOR_REAL_PYTHON:?}" -I -B -c '
"""Observe the runner probe without binding a network port."""

import errno
import os
import socket as fixture_socket
from unittest.mock import patch


def record_bind(stream: fixture_socket.socket, address: object) -> None:
    """Record the validated call before simulating an optional denial."""
    if (
        stream.family != fixture_socket.AF_INET
        or stream.type != fixture_socket.SOCK_STREAM
    ):
        raise ValueError("expected an IPv4 stream socket")
    if (
        not isinstance(address, tuple)
        or address != ("127.0.0.1", 0)
        or not isinstance(address[1], int)
        or isinstance(address[1], bool)
    ):
        raise ValueError("unexpected loopback bind")
    mode = os.environ["DOCTOR_MOCK_LOOPBACK"]
    with open(os.environ["DOCTOR_LOOPBACK_RECEIPT"], "a", encoding="ascii") as receipt:
        print(mode, file=receipt)
    if mode == "deny":
        raise PermissionError(errno.EACCES, "fixture denied bind")


with patch.object(fixture_socket.socket, "bind", record_bind):
    '"$2" || status=$?
    printf '%d\n' "${status}" >>"${DOCTOR_LOOPBACK_RECEIPT:?}" || exit 74
    exit "${status}"
fi
if [[ ${4:-} == */private-aria2-plan.py && -n ${DOCTOR_MOCK_PRIVATE_STATUS:-} ]]; then
    printf '%s\n' "${DOCTOR_MOCK_PRIVATE_RESULT:-untrusted-owner}"
    exit "${DOCTOR_MOCK_PRIVATE_STATUS}"
fi
exec "${DOCTOR_REAL_PYTHON:?}" "$@"
EOF_MOCK_PYTHON
    chmod 0755 -- \
        "${doctor_mock_bin}/aria2c" \
        "${doctor_mock_bin}/curl" \
        "${doctor_mock_bin}/git" \
        "${doctor_mock_bin}/python3"
    for command_name in "${doctor_required_commands[@]}"; do
        [[ ! -e ${doctor_mock_bin}/${command_name} ]] || continue
        command_path=$(command -v -- "${command_name}") \
            || fail "doctor test could not resolve required command: ${command_name}"
        ln -s -- "${command_path}" "${doctor_mock_bin}/${command_name}"
    done

    assert_status 0 'doctor emits a ready JSON report' \
        env \
        DOCTOR_MOCK_VERSION=3.15.0 \
        DOCTOR_VERSION_RECEIPT="${TEST_RUNNER_LOG_DIR}/python-minimum.status" \
        DOCTOR_MOCK_LOOPBACK=allow \
        DOCTOR_LOOPBACK_RECEIPT="${TEST_RUNNER_LOG_DIR}/loopback-allow.status" \
        DOCTOR_EXPECTED_SAFE_DIRECTORY="${project_dir}" \
        DOCTOR_REAL_ARIA2="${real_aria2}" \
        DOCTOR_REAL_GIT="${real_git}" \
        DOCTOR_REAL_PYTHON="${real_python}" \
        PATH="${doctor_mock_bin}:${PATH}" \
        SHFMT_TOOL_ROOT="${managed_shfmt_root}" \
        "${run_all}" --doctor --json
    assert_runner_receipt "${TEST_RUNNER_LOG_DIR}/python-minimum.status" 0 \
        'unexpected exit from the minimum Python version probe'
    assert_runner_receipt "${TEST_RUNNER_LOG_DIR}/loopback-allow.status" $'allow\n0' \
        'expected exactly one successful loopback bind and probe exit 0'
    doctor_output=${ASSERT_OUTPUT}
    if ! python3 -I -B - "${doctor_output}" <<'PY_READY_DOCTOR'
import json
import sys

report = json.loads(sys.argv[1])
checks = {item["id"]: item for item in report["checks"]}
version = report["schema_version"]
failed = report["required"]["failed"]
assert type(version) is int and version == 1, "invalid doctor schema_version"
assert report["ready"] is True, "invalid doctor ready"
assert type(failed) is int and failed == 0, "invalid doctor required.failed"
python_check, = (item for item in report["checks"] if item["id"] == "python-version")
assert python_check["level"] == "required" and python_check["status"] == "pass"
assert len(python_check["detail"].splitlines()) == 1
assert "3.15.0+fixture" in python_check["detail"].split()
assert checks["private-temp"]["status"] == "pass"
loopback, = (item for item in report["checks"] if item["id"] == "loopback-bind")
assert loopback["level"] == "required" and loopback["status"] == "pass"
assert checks["external-https"]["status"] == "pass"
assert checks["shfmt-cache"]["status"] == "pass"
assert checks["shfmt-ready"]["status"] == "pass"
assert checks["repository-state"]["status"] == "pass"
PY_READY_DOCTOR
    then
        fail 'doctor ready report is invalid or incomplete'
    fi

    assert_status 69 'doctor rejects Python below the minimum' \
        env \
        DOCTOR_MOCK_VERSION=3.14.99 \
        DOCTOR_VERSION_RECEIPT="${TEST_RUNNER_LOG_DIR}/python-older.status" \
        DOCTOR_REAL_ARIA2="${real_aria2}" \
        DOCTOR_REAL_GIT="${real_git}" \
        DOCTOR_REAL_PYTHON="${real_python}" \
        PATH="${doctor_mock_bin}:${PATH}" \
        SHFMT_TOOL_ROOT="${managed_shfmt_root}" \
        "${run_all}" --doctor --json
    assert_runner_receipt "${TEST_RUNNER_LOG_DIR}/python-older.status" 1 \
        'unexpected exit from the older Python version probe'
    if ! python3 -I -B - "${ASSERT_OUTPUT}" <<'PY_OLD_PYTHON_DOCTOR'
import json
import sys

report = json.loads(sys.argv[1])
failed = report["required"]["failed"]
assert report["ready"] is False and type(failed) is int and failed == 1
python_check, = (item for item in report["checks"] if item["id"] == "python-version")
assert python_check["level"] == "required" and python_check["status"] == "fail"
assert len(python_check["detail"].splitlines()) == 1
assert "3.14.99+fixture" in python_check["detail"].split()
PY_OLD_PYTHON_DOCTOR
    then
        fail 'doctor did not attribute the refusal to the older Python probe'
    fi

    for doctor_format in text json; do
        doctor_format_arguments=()
        [[ ${doctor_format} != json ]] || doctor_format_arguments=(--json)
        for private_probe_result in untrusted-owner private-exception-sentinel; do
            assert_status 69 "doctor reports private-path failure in ${doctor_format}" \
                env \
                DOCTOR_MOCK_PRIVATE_STATUS=1 \
                DOCTOR_MOCK_PRIVATE_RESULT="${private_probe_result}" \
                DOCTOR_REAL_ARIA2="${real_aria2}" \
                DOCTOR_REAL_GIT="${real_git}" \
                DOCTOR_REAL_PYTHON="${real_python}" \
                PATH="${doctor_mock_bin}:${PATH}" \
                SHFMT_TOOL_ROOT="${managed_shfmt_root}" \
                "${run_all}" --doctor "${doctor_format_arguments[@]}"
            doctor_output=${ASSERT_OUTPUT}
            if ! python3 -I -B - "${doctor_output}" "${doctor_format}" \
                "${private_probe_result}" <<'PY_PRIVATE_FAILURE_DOCTOR'
import json
import sys

output, format_name, reason = sys.argv[1:]
if format_name == 'json':
    report = json.loads(output)
    checks = {item['id']: item for item in report['checks']}
    version = report['schema_version']
    failed = report['required']['failed']
    assert type(version) is int and version == 1 and report['ready'] is False
    assert type(failed) is int and failed == 1
    assert checks['private-temp']['level'] == 'required'
    assert checks['private-temp']['status'] == 'fail'
    detail = checks['private-temp']['detail']
else:
    assert 'Result: NOT READY' in output
    detail = next(line for line in output.splitlines() if 'private-temp' in line)
    assert '[FAIL]' in detail
assert 'private-aria2-plan.py' in detail
assert 'compatible TMPDIR' in detail and 'authorized qualifying environment' in detail
assert 'do not weaken private-path validation' in detail
if reason == 'untrusted-owner':
    assert 'owner is neither root nor the effective user' in detail
else:
    assert 'probe failed or exceeded' in detail
assert 'private-exception-sentinel' not in output
PY_PRIVATE_FAILURE_DOCTOR
            then
                fail "doctor private-path ${doctor_format} failure report is invalid"
            fi
        done
    done

    assert_status 0 'doctor keeps external HTTPS optional' \
        env \
        DOCTOR_MOCK_CURL_STATUS=1 \
        DOCTOR_REAL_ARIA2="${real_aria2}" \
        DOCTOR_REAL_GIT="${real_git}" \
        DOCTOR_REAL_PYTHON="${real_python}" \
        PATH="${doctor_mock_bin}:${PATH}" \
        SHFMT_TOOL_ROOT="${managed_shfmt_root}" \
        "${run_all}" --doctor --json
    doctor_output=${ASSERT_OUTPUT}
    if ! python3 -I -B - "${doctor_output}" <<'PY_OFFLINE_DOCTOR'
import json
import sys

report = json.loads(sys.argv[1])
checks = {item["id"]: item for item in report["checks"]}
assert report["ready"] is True
missing_checks = [
    item for item in report["checks"]
    if item["level"] == "optional" and item["status"] == "missing"
]
missing = report["optional"]["missing"]
assert type(missing) is int and missing == len(missing_checks)
assert missing >= 1
assert checks["external-https"]["status"] == "missing"
PY_OFFLINE_DOCTOR
    then
        fail 'doctor optional-network report is invalid'
    fi

    assert_status 69 'doctor fails closed when loopback binding is blocked' \
        env \
        DOCTOR_MOCK_LOOPBACK=deny \
        DOCTOR_LOOPBACK_RECEIPT="${TEST_RUNNER_LOG_DIR}/loopback-deny.status" \
        DOCTOR_REAL_ARIA2="${real_aria2}" \
        DOCTOR_REAL_GIT="${real_git}" \
        DOCTOR_REAL_PYTHON="${real_python}" \
        PATH="${doctor_mock_bin}:${PATH}" \
        SHFMT_TOOL_ROOT="${managed_shfmt_root}" \
        "${run_all}" --doctor --json
    assert_runner_receipt "${TEST_RUNNER_LOG_DIR}/loopback-deny.status" $'deny\n1' \
        'expected exactly one denied loopback bind and probe exit 1'
    doctor_output=${ASSERT_OUTPUT}
    if ! python3 -I -B - "${doctor_output}" <<'PY_BLOCKED_DOCTOR'
import json
import sys

report = json.loads(sys.argv[1])
loopback, = (item for item in report["checks"] if item["id"] == "loopback-bind")
failed = report["required"]["failed"]
assert report["ready"] is False
assert type(failed) is int and failed == 1
assert loopback["level"] == "required" and loopback["status"] == "fail"
PY_BLOCKED_DOCTOR
    then
        fail 'doctor blocked-loopback report is invalid'
    fi

    assert_status 69 'doctor rejects an unusable shfmt cache target' \
        env \
        DOCTOR_REAL_ARIA2="${real_aria2}" \
        DOCTOR_REAL_GIT="${real_git}" \
        DOCTOR_REAL_PYTHON="${real_python}" \
        PATH="${doctor_mock_bin}:${PATH}" \
        SHFMT_TOOL_ROOT=/dev/null \
        "${run_all}" --doctor --json
    doctor_output=${ASSERT_OUTPUT}
    if ! python3 -I -B - "${doctor_output}" <<'PY_UNUSABLE_SHFMT_DOCTOR'
import json
import sys

report = json.loads(sys.argv[1])
checks = {item["id"]: item for item in report["checks"]}
assert report["ready"] is False
assert checks["shfmt-cache"]["status"] == "unavailable"
assert checks["shfmt-ready"]["status"] == "fail"
PY_UNUSABLE_SHFMT_DOCTOR
    then
        fail 'doctor unusable-shfmt report is invalid'
    fi

    [[ ! -e ${offline_shfmt_root} ]] \
        || fail 'doctor offline shfmt fixture unexpectedly exists before diagnosis'
    assert_status 69 'doctor requires HTTPS when verified shfmt is absent' \
        env \
        DOCTOR_MOCK_CURL_STATUS=1 \
        DOCTOR_REAL_ARIA2="${real_aria2}" \
        DOCTOR_REAL_GIT="${real_git}" \
        DOCTOR_REAL_PYTHON="${real_python}" \
        PATH="${doctor_mock_bin}:${PATH}" \
        SHFMT_TOOL_ROOT="${offline_shfmt_root}" \
        "${run_all}" --doctor --json
    doctor_output=${ASSERT_OUTPUT}
    if ! python3 -I -B - "${doctor_output}" <<'PY_OFFLINE_SHFMT_DOCTOR'
import json
import sys

report = json.loads(sys.argv[1])
checks = {item["id"]: item for item in report["checks"]}
assert report["ready"] is False
assert checks["external-https"]["status"] == "missing"
assert checks["shfmt-ready"]["status"] == "fail"
PY_OFFLINE_SHFMT_DOCTOR
    then
        fail 'doctor offline-shfmt report is invalid'
    fi
    [[ ! -e ${offline_shfmt_root} ]] \
        || fail 'doctor populated the managed shfmt cache during diagnosis'

    if [[ ${project_has_git_metadata} == true ]]; then
        assert_status 69 'doctor requires usable Git inside a Git checkout' \
            env \
            DOCTOR_MOCK_GIT_STATUS=127 \
            DOCTOR_REAL_ARIA2="${real_aria2}" \
            DOCTOR_REAL_GIT="${real_git}" \
            DOCTOR_REAL_PYTHON="${real_python}" \
            PATH="${doctor_mock_bin}:${PATH}" \
            SHFMT_TOOL_ROOT="${managed_shfmt_root}" \
            "${run_all}" --doctor --json
        doctor_output=${ASSERT_OUTPUT}
        if ! python3 -I -B - "${doctor_output}" <<'PY_UNUSABLE_GIT_DOCTOR'
import json
import sys

report = json.loads(sys.argv[1])
checks = {item["id"]: item for item in report["checks"]}
assert report["ready"] is False
assert checks["repository-state"]["level"] == "required"
assert checks["repository-state"]["status"] == "fail"
PY_UNUSABLE_GIT_DOCTOR
        then
            fail 'doctor unusable-Git report is invalid'
        fi
    else
        assert_status 0 'doctor does not require Git in a source archive' \
            env \
            DOCTOR_MOCK_GIT_STATUS=127 \
            DOCTOR_REAL_ARIA2="${real_aria2}" \
            DOCTOR_REAL_GIT="${real_git}" \
            DOCTOR_REAL_PYTHON="${real_python}" \
            PATH="${doctor_mock_bin}:${PATH}" \
            SHFMT_TOOL_ROOT="${managed_shfmt_root}" \
            "${run_all}" --doctor --json
        doctor_output=${ASSERT_OUTPUT}
        if ! python3 -I -B - "${doctor_output}" <<'PY_ARCHIVE_GIT_DOCTOR'
import json
import sys

report = json.loads(sys.argv[1])
checks = {item["id"]: item for item in report["checks"]}
assert report["ready"] is True
assert checks["repository-state"]["level"] == "info"
assert checks["repository-state"]["status"] == "pass"
assert "source-archive" in checks["repository-state"]["detail"]
PY_ARCHIVE_GIT_DOCTOR
        then
            fail 'doctor source-archive Git report is invalid'
        fi
    fi

    for aria2_probe_mode in control malformed partial-character; do
        assert_status 0 "doctor JSON escapes the ${aria2_probe_mode} version" \
            env \
            DOCTOR_MOCK_ARIA2_MODE="${aria2_probe_mode}" \
            DOCTOR_REAL_ARIA2="${real_aria2}" \
            DOCTOR_REAL_GIT="${real_git}" \
            DOCTOR_REAL_PYTHON="${real_python}" \
            PATH="${doctor_mock_bin}:${PATH}" \
            SHFMT_TOOL_ROOT="${managed_shfmt_root}" \
            "${run_all}" --doctor --json
        doctor_output=${ASSERT_OUTPUT}
        if ! python3 -I -B - "${aria2_probe_mode}" "${doctor_output}" <<'PY_CONTROL_JSON_DOCTOR'
import json
import os
import sys

report = json.loads(os.fsencode(sys.argv[2]).decode("utf-8"))
checks = {item["id"]: item for item in report["checks"]}
expected = {
    "control": "aria2 version \x01control é中",
    "malformed": r"non-UTF-8 bytes (Bash-quoted): $'aria2 version \377malformed'",
    "partial-character": "non-UTF-8 bytes (Bash-quoted): $'" + " " * 4095 + r"\303'",
}
assert checks["version:aria2c"]["status"] == "pass"
assert checks["version:aria2c"]["detail"] == expected[sys.argv[1]]
PY_CONTROL_JSON_DOCTOR
        then
            fail "doctor ${aria2_probe_mode} JSON report is invalid"
        fi
    done

    for aria2_probe_mode in flood stall; do
        signal_receipt="${TEST_RUNNER_LOG_DIR}/${aria2_probe_mode}.signal"
        [[ ! -e ${signal_receipt} && ! -L ${signal_receipt} ]] \
            || test_error "doctor ${aria2_probe_mode} signal receipt already exists"
        expected_signal=PIPE
        if [[ ${aria2_probe_mode} == stall ]]; then
            expected_signal=TERM
            mkfifo -- "${signal_receipt}.fifo" \
                || test_error 'Cannot prepare the private doctor stall FIFO.'
        fi
        # A non-interactive Bash cannot trap a signal ignored on entry.
        # Unblock and reset just the signal this isolated producer must report.
        assert_status 0 "doctor bounds ${aria2_probe_mode} version output" \
            timeout --signal=TERM --kill-after=1s 8s \
            env --default-signal="${expected_signal}" \
            DOCTOR_BOUND_RECEIPT="${signal_receipt}" \
            DOCTOR_MOCK_ARIA2_MODE="${aria2_probe_mode}" \
            DOCTOR_REAL_ARIA2="${real_aria2}" \
            DOCTOR_REAL_GIT="${real_git}" \
            DOCTOR_REAL_PYTHON="${real_python}" \
            PATH="${doctor_mock_bin}:${PATH}" \
            SHFMT_TOOL_ROOT="${managed_shfmt_root}" \
            "${run_all}" --doctor --json
        [[ -s ${signal_receipt} ]] \
            || fail "doctor ${aria2_probe_mode} produced no ${expected_signal} receipt"
        assert_runner_receipt "${signal_receipt}" "${expected_signal}" \
            "doctor ${aria2_probe_mode} expected exactly one ${expected_signal} line"
        doctor_output=${ASSERT_OUTPUT}
        if ! python3 -I -B - "${doctor_output}" <<'PY_BOUNDED_VERSION_DOCTOR'
import json
import sys

report = json.loads(sys.argv[1])
checks = {item["id"]: item for item in report["checks"]}
assert report["ready"] is True
assert checks["version:aria2c"]["status"] == "unavailable"
PY_BOUNDED_VERSION_DOCTOR
        then
            fail "doctor ${aria2_probe_mode} version report is invalid"
        fi
    done
}

main() {
    local duration=''
    local first_log
    local second_log
    local first_completion
    local second_completion
    local first_end_ms=''
    local second_end_ms=''
    local completed_slot=''
    local blocked_slot
    local ready_slot
    local release_file
    local release_fd
    local failure_log
    local failure_completion
    local status=0

    for command_name in bash cat chmod env ln mkdir mkfifo mktemp ps python3 rm sed setsid sleep timeout tr; do
        require_test_command "${command_name}"
    done

    trap test_runner_exit_cleanup EXIT
    trap 'return 129' HUP
    trap 'return 130' INT
    trap 'return 143' TERM
    test_runner_initialize

    test_ordinary_exit_descendant_cleanup
    test_doctor_optimization_isolation
    test_doctor_private_path_contract

    test_runner_format_duration 1234 duration
    assert_equals '1.234s' "${duration}" 'millisecond duration formatting'

    test_runner_format_duration 00008 duration
    assert_equals '0.008s' "${duration}" 'leading zeros preserve decimal milliseconds'
    test_runner_format_duration 010 duration
    assert_equals '0.010s' "${duration}" 'leading zero does not select octal'
    test_runner_format_duration 9223372036854775808 duration
    assert_equals '9223372036854775.808s' "${duration}" 'duration exceeds the shell integer range'
    test_runner_format_duration 0000 duration
    assert_equals '0.000s' "${duration}" 'zero duration has a decimal point and three places'
    local french_decimal
    if french_decimal=$(env LC_ALL=fr_FR.utf8 locale decimal_point 2>/dev/null) && [[ ${french_decimal} == , ]]; then
        status=0
        # The French collation orders some non-ASCII digits alongside 0..9.
        # shellcheck disable=SC2310
        LC_ALL=fr_FR.utf8 test_runner_format_duration '١٢٣' duration || status=$?
        assert_equals '2' "${status}" 'duration machine syntax rejects non-ASCII decimal digits'
        assert_equals '0.000s' "${duration}" 'rejected duration leaves the previous value intact'
    else
        printf '%s\n' 'SKIP: French decimal locale unavailable for the duration boundary.'
    fi

    # A signal delivered in the launch/registration critical section must be
    # retained for replay instead of running cleanup against incomplete arrays.
    TEST_RUNNER_STARTING_CHILD=true
    test_runner_handle_signal TERM 143
    assert_equals 'TERM' "${TEST_RUNNER_DEFERRED_SIGNAL}" \
        'startup signal is deferred until child registration'
    assert_equals '143' "${TEST_RUNNER_DEFERRED_STATUS}" \
        'deferred startup signal preserves its exit status'
    test_runner_handle_signal INT 130
    assert_equals 'TERM' "${TEST_RUNNER_DEFERRED_SIGNAL}" \
        'first startup signal remains authoritative'
    TEST_RUNNER_STARTING_CHILD=false
    test_runner_handle_signal INT 130
    assert_equals 'TERM' "${TEST_RUNNER_DEFERRED_SIGNAL}" \
        'first deferred signal remains authoritative after registration'
    assert_equals '143' "${TEST_RUNNER_DEFERRED_STATUS}" \
        'later signal cannot replace deferred exit status'
    TEST_RUNNER_DEFERRED_SIGNAL=''
    TEST_RUNNER_DEFERRED_STATUS=''

    failure_log="${TEST_RUNNER_LOG_DIR}/failure.log"
    test_runner_start_child 0 "${failure_log}" bash -c \
        'printf "%s\n" expected-failure; exit 17'
    status=0
    # The synthetic failure is the value under test.
    # shellcheck disable=SC2310
    test_runner_wait_child 0 || status=$?
    assert_equals '17' "${status}" 'child status preservation'
    assert_file_has_line "${failure_log}" 'expected-failure' \
        'failed child buffered output'

    # Exercise both slot placements. Only the barrier determines which child
    # can finish; wait-any need not sort children that are already both ready.
    for blocked_slot in 0 1; do
        ready_slot=$((1 - blocked_slot))
        first_log="${TEST_RUNNER_LOG_DIR}/first-${blocked_slot}.log"
        second_log="${TEST_RUNNER_LOG_DIR}/second-${blocked_slot}.log"
        first_completion="${TEST_RUNNER_LOG_DIR}/first-${blocked_slot}.completed"
        second_completion="${TEST_RUNNER_LOG_DIR}/second-${blocked_slot}.completed"
        release_file="${TEST_RUNNER_LOG_DIR}/first-${blocked_slot}.release"
        mkfifo -- "${release_file}"
        # Opening both ends prevents an unbounded FIFO open. The child's read
        # timeout is a failure bound, never an instruction to finish first.
        exec {release_fd}<>"${release_file}"
        # Expand the release argument and value inside the child shell.
        # shellcheck disable=SC2016
        test_runner_start_timed_child \
            "${blocked_slot}" "${first_log}" "${first_completion}" bash -c \
            'IFS= read -r -t 5 release <"$1" || exit 70
             [[ ${release} == go ]] || exit 70
             printf "%s\n" first' bash "${release_file}"
        test_runner_start_timed_child \
            "${ready_slot}" "${second_log}" "${second_completion}" bash -c \
            'printf "%s\n" second'
        test_runner_wait_any completed_slot
        assert_equals "${ready_slot}" "${completed_slot}" \
            'wait-any returns the only completed child slot'
        [[ ! -e ${first_completion} ]] \
            || fail 'blocked child completed before its explicit release'
        printf 'go\n' >&"${release_fd}"
        exec {release_fd}>&-
        test_runner_wait_any completed_slot
        assert_equals "${blocked_slot}" "${completed_slot}" \
            'wait-any returns the released child slot'

        test_runner_read_completion "${first_completion}" first_end_ms
        test_runner_read_completion "${second_completion}" second_end_ms
        # Causal ordering is established above; millisecond rounding can make
        # two distinct completion instants have the same recorded value.
        ((second_end_ms <= first_end_ms)) \
            || fail 'parallel child completion order was not recorded accurately'

        assert_file_has_line "${first_log}" first 'first concurrent child output'
        assert_file_has_line "${second_log}" second 'second concurrent child output'
    done

    failure_completion="${TEST_RUNNER_LOG_DIR}/timed-failure.completed"
    test_runner_start_timed_child \
        2 "${failure_log}" "${failure_completion}" bash -c 'exit 23'
    status=0
    # The synthetic wait-any failure is the value under test.
    # shellcheck disable=SC2310
    test_runner_wait_any completed_slot || status=$?
    assert_equals '2' "${completed_slot}" \
        'wait-any releases a failed child slot'
    assert_equals '23' "${status}" \
        'wait-any preserves a failed child status'

    assert_equals '0' "${#TEST_RUNNER_CHILD_PIDS[@]}" \
        'all concurrent child slots are released'
    assert_equals '0' "${#TEST_RUNNER_CHILD_PGIDS[@]}" \
        'all concurrent process-group slots are released'
    assert_equals '0' "${#TEST_RUNNER_CHILD_COMPLETIONS[@]}" \
        'all concurrent completion slots are released'
    assert_equals '0' "${#TEST_RUNNER_CHILD_TOKENS[@]}" \
        'all concurrent child-token slots are released'
    assert_equals '0' "${#TEST_RUNNER_CHILD_START_TIMES[@]}" \
        'all concurrent child start-time slots are released'

    test_completion_record_bytes
    test_first_dispatched_signal
    test_startup_signal_registration_stress
    test_startup_signal_final_transition
    test_parallel_repeat_runner
    test_repeat_report_preserves_child_failure
    test_repeat_clock_preserves_child_failure
    test_ffmpeg_cancellation_group_registration
    test_retained_scheduler_slots
    test_recycled_child_identity_guard
    test_delayed_child_identity_handshake
    test_child_identity_record_bytes
    test_partial_child_identity_handshake
    test_pre_identity_stopped_launcher_signal
    test_signal_resistant_sanitized_child
    test_startup_foreground_statuses
    test_monitor_runner_session_handoff
    test_real_tool_engine_supervision
    test_real_tool_optimization_isolation
    test_real_tool_cifs_qualification_gate
    test_mock_child_subreaping
    test_mock_process_scan_contract
    test_mock_group_dispatch
    test_private_plan_dispatch
    test_runtime_hardening_group_dispatch
    test_run_all_manifest_execution
    test_run_all_doctor_contract

    printf 'Test-runner integration passed.\n'
}

main "$@"
