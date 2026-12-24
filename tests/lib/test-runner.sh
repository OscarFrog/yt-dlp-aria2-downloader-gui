#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/lib/test-runner.sh
# Purpose     : Supervise timed validation children and their process groups.
# ==============================================================================

# This sourced library deliberately leaves shell options and traps to its
# caller. Child commands run in dedicated sessions so a failing test, runner
# interruption, or timeout can terminate the supervised process group.

TEST_RUNNER_LOG_DIR=''
TEST_RUNNER_LOG_IDENTITY=''
TEST_RUNNER_SIGNAL_CLEANUP_ATTEMPTED=false
TEST_RUNNER_CHILD_PIDS=()
TEST_RUNNER_CHILD_PGIDS=()
TEST_RUNNER_CHILD_COMPLETIONS=()
TEST_RUNNER_CHILD_TOKENS=()
TEST_RUNNER_CHILD_START_TIMES=()
TEST_RUNNER_KILLED_GROUPS=()
TEST_RUNNER_CHILD_SEQUENCE=0
TEST_RUNNER_STARTING_CHILD=false
TEST_RUNNER_DEFERRED_SIGNAL=''
TEST_RUNNER_DEFERRED_STATUS=''
TEST_RUNNER_TERMINATION_POLL_ATTEMPTS=${YTDLP_ARIA2_TEST_RUNNER_TERMINATION_POLL_ATTEMPTS:-50}

# Keep diagnostic writes in subshells so SIGPIPE cannot replace the original
# status. Leave signal handling unchanged for supervised children.
# Validate the bounded grace-period override used by the runner's own signal
# integration test. Ordinary callers retain fifty 100 ms polls (five seconds).
test_runner_validate_termination_poll_attempts() {
    if [[ ! ${TEST_RUNNER_TERMINATION_POLL_ATTEMPTS} =~ ^[0123456789]{1,3}$ ]]; then
        (printf '%s\n' \
            'Error: test-runner termination poll attempts must be an integer from 1 through 600.' >&2) || :
        return 64
    fi
    TEST_RUNNER_TERMINATION_POLL_ATTEMPTS=$((10#${TEST_RUNNER_TERMINATION_POLL_ATTEMPTS}))
    if ((TEST_RUNNER_TERMINATION_POLL_ATTEMPTS < 1 || \
        TEST_RUNNER_TERMINATION_POLL_ATTEMPTS > 600)); then
        (printf '%s\n' \
            'Error: test-runner termination poll attempts must be an integer from 1 through 600.' >&2) || :
        return 64
    fi
}

# Return a monotonic timestamp in milliseconds.
test_runner_now_ms() {
    python3 -I -B - <<'PY_NOW'
import time

print(time.monotonic_ns() // 1_000_000)
PY_NOW
}

# Format a non-negative millisecond duration into the named caller variable.
test_runner_format_duration() {
    (($# == 2)) || return 2
    # Match the decimal seconds and three millisecond digits without shell
    # arithmetic. Padding lets the same expression cover values below 1000.
    [[ -n $1 && 000$1 =~ ^0*([123456789][0123456789]*)?([0123456789]{3})$ ]] || return 2
    printf -v "$2" '%s.%ss' "${BASH_REMATCH[1]:-0}" "${BASH_REMATCH[2]}"
}

# Replay a reaped child's result and keep its failure separate from reporting errors.
# An unavailable end time carries its observation status separately from the child.
# Isolate each builtin write just like the external log replay.
test_runner_report_result() {
    (($# == 7 || $# == 8)) || return 2
    local label=$1 child_status=$2 elapsed_ms=$3 log_file=$4 completed_file=$5
    local -n first_child_status=$6 first_report_status=$7
    local duration='unavailable'
    local duration_status=${8:-0} heading_status=0 replay_status=0 summary_status=0 remove_status=0
    local error_status

    if ((child_status != 0 && first_child_status == 0)); then
        first_child_status=${child_status}
    fi
    if ((duration_status == 0)); then
        test_runner_format_duration "${elapsed_ms}" duration || duration_status=$?
    fi
    (printf '\n=== %s ===\n' "${label}") || heading_status=$?
    cat -- "${log_file}" || replay_status=$?
    if ((child_status == 0)); then
        (printf '%s: PASS (%s)\n' "${label}" "${duration}") || summary_status=$?
    else
        (printf '%s: FAIL (status %d, %s)\n' \
            "${label}" "${child_status}" "${duration}" >&2) || summary_status=$?
    fi
    rm -f -- "${log_file}" "${completed_file}" || remove_status=$?
    for error_status in "${duration_status}" "${heading_status}" "${replay_status}" "${summary_status}" "${remove_status}"; do
        if ((error_status != 0)); then
            ((first_report_status != 0)) || first_report_status=${error_status}
            (printf 'Error: incomplete report for %s (duration %d, heading %d, replay %d, summary %d, removal %d).\n' \
                "${label}" "${duration_status}" "${heading_status}" "${replay_status}" "${summary_status}" "${remove_status}" >&2) || :
            break
        fi
    done
}

# Resolve a leaf under its current parent and distinguish an absent name from
# an observation error. The private parent is controlled by the caller.
_test_runner_log_state() {
    python3 -I -B - "$1" "$2" <<'PY_LOG_STATE'
import os
import stat
import sys

path, expected = sys.argv[1:]
parent, name = os.path.split(path)

def inspect():
    descriptor = os.open(parent or ".", os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        directory = os.fstat(descriptor)
        parent_identity = f"{directory.st_dev}:{directory.st_ino}"
        if expected and parent_identity != expected.rsplit("/", 1)[0]:
            raise ValueError
        try:
            leaf = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
        except FileNotFoundError:
            if not expected:
                raise
            return "absent"
        identity = f"{parent_identity}/{leaf.st_dev}:{leaf.st_ino}"
        if (not stat.S_ISDIR(leaf.st_mode) or leaf.st_uid != os.geteuid()
                or (expected and expected != identity)):
            raise ValueError
        return identity
    finally:
        primary = sys.exception()
        try:
            os.close(descriptor)
        except OSError as cause:
            if primary is None:
                raise
            print(f"Error: runner log parent close failed (errno {cause.errno}).", file=sys.stderr)

try:
    print(inspect())
except ValueError:
    print("Error: refusing a changed runner log directory or parent.", file=sys.stderr)
    sys.exit(70)
except OSError as cause:
    print(f"Error: runner log directory observation failed (errno {cause.errno}).", file=sys.stderr)
    sys.exit(70)
PY_LOG_STATE
}

# Create the private directory used for deterministic parallel-suite logs.
test_runner_initialize() {
    local log_leaf

    if ! command -v cmp >/dev/null 2>&1; then
        (printf '%s\n' 'Error: required test-runner command is absent: cmp' >&2) || :
        return 127
    fi
    ((${#TEST_RUNNER_CHILD_PIDS[@]} == 0)) || return 70
    ((${#TEST_RUNNER_CHILD_PGIDS[@]} == 0)) || return 70
    ((${#TEST_RUNNER_CHILD_COMPLETIONS[@]} == 0)) || return 70
    ((${#TEST_RUNNER_CHILD_TOKENS[@]} == 0)) || return 70
    ((${#TEST_RUNNER_CHILD_START_TIMES[@]} == 0)) || return 70
    ((${#TEST_RUNNER_KILLED_GROUPS[@]} == 0)) || return 70
    ((TEST_RUNNER_CHILD_SEQUENCE == 0)) || return 70
    [[ -z ${TEST_RUNNER_LOG_DIR} ]] || return 70
    [[ ${TEST_RUNNER_STARTING_CHILD} == false ]] || return 70
    [[ -z ${TEST_RUNNER_DEFERRED_SIGNAL} ]] || return 70
    [[ -z ${TEST_RUNNER_DEFERRED_STATUS} ]] || return 70

    test_runner_validate_termination_poll_attempts || return
    TEST_RUNNER_LOG_DIR=$(mktemp -d) || return 70
    if ! TEST_RUNNER_LOG_IDENTITY=$(_test_runner_log_state "${TEST_RUNNER_LOG_DIR}" ''); then
        log_leaf=${TEST_RUNNER_LOG_DIR##*/}
        # GNU mktemp supplies this opaque basename. Do not print unchecked
        # environment paths or remove a directory whose identity is unknown.
        if [[ ${log_leaf} =~ ^tmp\.[a-zA-Z0-9]{10}$ ]]; then
            (printf 'Error: runner log admission failed; inspect %s under the selected temporary directory.\n' \
                "${log_leaf}" >&2) || :
        else
            (printf '%s\n' 'Error: runner log admission failed; its unverified path is retained.' >&2) || :
        fi
        return 70
    fi
}

# Replace the background Bash subshell with a Python session supervisor. The
# supervisor retains the private identity while the command runs, records an
# optional monotonic completion time, and returns the command's exact status.
_test_runner_exec_child() {
    exec python3 -I -B - "$@" <<'PY_CHILD'
import ctypes
import os
import signal
import sys
import time

# Bash starts asynchronous commands with SIGINT/SIGQUIT ignored when job
# control is disabled. Restore inherited dispositions before the new session.
for signal_name in ("SIGINT", "SIGQUIT", "SIGPIPE", "SIGXFSZ"):
    signal_number = getattr(signal, signal_name, None)
    if signal_number is not None:
        signal.signal(signal_number, signal.SIG_DFL)

completion_path = sys.argv[1]
command = sys.argv[2:]
managed_signals = tuple(
    signal_number
    for signal_name in ("SIGHUP", "SIGINT", "SIGTERM")
    if (signal_number := getattr(signal, signal_name, None)) is not None
)
previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, managed_signals)
# A monitor-mode launcher already leads a group, so it cannot call setsid
# directly. Join the still-parented group first, with managed signals blocked,
# then create the dedicated session without replacing the authenticated PID.
try:
    if os.getpgrp() == os.getpid():
        os.setpgid(0, os.getpgid(os.getppid()))
    os.setsid()
except OSError:
    os._exit(70)

# Adopt orphaned descendants before the command can fork. Keeping those PIDs
# as unreaped direct children permits safe individual KILL escalation without
# killing this session leader or losing the original command's exit status.
libc = ctypes.CDLL(None, use_errno=True)
if libc.prctl(36, 1, 0, 0, 0) != 0:
    os._exit(70)

def exec_command():
    for signal_number in managed_signals:
        signal.signal(signal_number, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
    try:
        os.execvp(command[0], command)
    except FileNotFoundError:
        os._exit(127)
    except OSError:
        os._exit(126)

try:
    child_pid = os.fork()
except OSError:
    os._exit(70)
if child_pid == 0:
    exec_command()

termination_requested = False


def remember_termination(_signal_number, _frame):
    global termination_requested
    termination_requested = True


for signal_number in managed_signals:
    signal.signal(signal_number, remember_termination)
signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)

while True:
    try:
        _, wait_status = os.waitpid(child_pid, 0)
        break
    except InterruptedError:
        continue

own_pid = os.getpid()
own_pgid = os.getpgrp()


def reap_adopted_children():
    while True:
        try:
            reaped_pid, _status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if not reaped_pid:
            return


def live_group_members():
    members = []
    with os.scandir("/proc") as entries:
        for entry in entries:
            if not entry.name.isdigit() or int(entry.name) == own_pid:
                continue
            try:
                with open(f"/proc/{entry.name}/stat", encoding="ascii", errors="replace") as process_file:
                    fields = process_file.read().rsplit(") ", 1)[1].split()
            except (FileNotFoundError, ProcessLookupError):
                continue
            if (len(fields) >= 4 and fields[0] not in {"Z", "X"}
                    and fields[2] == str(own_pgid) and fields[3] == str(own_pgid)):
                members.append(int(entry.name))
    return members


# Ordinary success/failure must not release the sentinel while descendants
# still consume logs or other resources. The existing runner grace period also
# bounds this cleanup; cancellation retains the outer runner's escalation.
ordinary_cleanup = not termination_requested
cleanup_deadline = time.monotonic() + int(os.environ.get(
    "YTDLP_ARIA2_TEST_RUNNER_TERMINATION_POLL_ATTEMPTS", "50")) / 10
cleanup_failed = False
sent_term = False
while True:
    reap_adopted_children()
    try:
        members = live_group_members()
    except (OSError, IndexError):
        cleanup_failed = True
        break
    if not members:
        reap_adopted_children()
        break
    if ordinary_cleanup:
        if not sent_term:
            os.killpg(own_pgid, signal.SIGTERM)
            sent_term = True
        if time.monotonic() >= cleanup_deadline:
            for pid in members:
                try:
                    # WNOWAIT preserves child ownership until after signaling.
                    # Non-children cannot gain authority from a numeric PID.
                    state = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                    if state is None:
                        os.kill(pid, signal.SIGKILL)
                except (ChildProcessError, ProcessLookupError):
                    continue
            if time.monotonic() >= cleanup_deadline + 2:
                cleanup_failed = True
                break
    time.sleep(0.05)

if cleanup_failed:
    print("Error: validation descendants did not reach confirmed quiescence.", file=sys.stderr, flush=True)

if completion_path:
    try:
        with open(completion_path, "x", encoding="ascii") as completion_file:
            completion_file.write(f"{time.monotonic_ns() // 1_000_000}\n")
    except OSError as error:
        # An unusable receipt is a harness failure. Keep the separately
        # observed command outcome in the worker log before returning 70.
        if os.WIFEXITED(wait_status):
            outcome = f"exited with status {os.WEXITSTATUS(wait_status)}"
        elif os.WIFSIGNALED(wait_status):
            outcome = f"terminated by signal {os.WTERMSIG(wait_status)}"
        else:
            outcome = "has an unknown wait status"
        try:
            print(f"Error: validation completion record could not be published "
                  f"(errno {error.errno}); command {outcome}.", file=sys.stderr, flush=True)
        finally:
            os._exit(70)

if os.WIFEXITED(wait_status):
    command_status = os.WEXITSTATUS(wait_status)
    os._exit(command_status or (70 if cleanup_failed else 0))
if os.WIFSIGNALED(wait_status):
    os._exit(min(128 + os.WTERMSIG(wait_status), 255))
os._exit(70)
PY_CHILD
}

# Export one private identity and publish the launcher start time only inside
# the asynchronous child before the overridable execution trampoline runs.
_test_runner_launch_child() {
    (($# >= 4)) || return 2
    local child_token=$1
    local identity_file=$2
    local launcher_pid=${BASHPID}
    local launcher_start_time=''
    shift 2

    export YTDLP_ARIA2_TEST_RUNNER_CHILD_TOKEN=${child_token}
    test_runner_read_start_time launcher_start_time "${launcher_pid}" \
        || return 70
    set -o noclobber
    if ! printf '%s %s\n' "${launcher_pid}" "${launcher_start_time}" \
        >"${identity_file}"; then
        set +o noclobber
        return 70
    fi
    set +o noclobber
    _test_runner_exec_child "$@"
}

# Read one complete launcher identity from the private handoff file. The file
# can be visible briefly before printf has published its full record. Return
# 1 while incomplete, 70 for a malformed complete line, or the comparison
# error. The caller retains cleanup ownership and replays its first signal.
test_runner_read_child_identity() {
    (($# == 3)) || return 2
    local output_name=$1
    local identity_file=$2
    local expected_pid=$3
    local identity_pid=''
    local identity_start_time=''
    local identity_trailing=''

    [[ ${expected_pid} =~ ^[123456789][0123456789]*$ ]] || return 2
    [[ -f ${identity_file} && ! -L ${identity_file} ]] || return 1
    # An open failure is a harness fault. An opened handoff may still be
    # awaiting its first complete line. Bash restores fd 3 on either return.
    {
        IFS=' ' read -r identity_pid identity_start_time identity_trailing <&3 || return 1
    } 3<"${identity_file}" || return 70
    [[ ${identity_pid} == "${expected_pid}" &&
        ${identity_start_time} =~ ^[123456789][0123456789]*$ &&
        -z ${identity_trailing} ]] || return 70
    # read ignores NUL and stops at the first newline. Authenticate the
    # publisher's single, complete record before returning its start time.
    cmp -s -- "${identity_file}" - <<<"${expected_pid} ${identity_start_time}" || {
        local comparison_status=$?
        # A complete line that differs from the publication cannot become a
        # valid partial handoff. Preserve a comparator fault separately.
        ((comparison_status != 1)) || return 70
        return "${comparison_status}"
    }
    printf -v "${output_name}" '%s' "${identity_start_time}"
}

# Close the startup critical section and replay the first fatal signal if one
# arrived before child registration reached a stable final state.
test_runner_finish_start_transition() {
    local deferred_signal=''
    local deferred_status=''

    if [[ -n ${TEST_RUNNER_DEFERRED_SIGNAL} ]]; then
        deferred_signal=${TEST_RUNNER_DEFERRED_SIGNAL}
        deferred_status=${TEST_RUNNER_DEFERRED_STATUS}
        # Close the final registration-to-replay window before exposing the
        # completed state. A later signal must not supersede the first request.
        trap '' HUP INT TERM
        TEST_RUNNER_STARTING_CHILD=false
        TEST_RUNNER_DEFERRED_SIGNAL=''
        TEST_RUNNER_DEFERRED_STATUS=''
        test_runner_handle_signal "${deferred_signal}" "${deferred_status}"
    else
        TEST_RUNNER_STARTING_CHILD=false
        # A trap may have run after the condition above was evaluated but
        # before STARTING_CHILD became false. Replay that final narrow window.
        if [[ -n ${TEST_RUNNER_DEFERRED_SIGNAL} ]]; then
            deferred_signal=${TEST_RUNNER_DEFERRED_SIGNAL}
            deferred_status=${TEST_RUNNER_DEFERRED_STATUS}
            trap '' HUP INT TERM
            TEST_RUNNER_DEFERRED_SIGNAL=''
            TEST_RUNNER_DEFERRED_STATUS=''
            test_runner_handle_signal "${deferred_signal}" "${deferred_status}"
        fi
    fi
}

# Start one command with an optional completion-time record.
_test_runner_start_child() {
    (($# >= 4)) || return 2
    local slot=$1
    local log_file=$2
    local completion_file=$3
    local child_token=''
    local child_pid=''
    local child_start_time=''
    local identity_file=''
    local parent_observed_start_time=''
    local last_identity_read=false
    local command_status=0
    local runner_pid=${BASHPID}
    shift 3

    [[ ${slot} =~ ^[0-9]+$ ]] || return 2
    (($# > 0)) || return 2
    [[ -z ${TEST_RUNNER_CHILD_PIDS[${slot}]:-} ]] || return 70
    if [[ -n ${completion_file} &&
        (-e ${completion_file} || -L ${completion_file}) ]]; then
        return 70
    fi
    [[ ${TEST_RUNNER_STARTING_CHILD} == false ]] || return 70
    [[ -z ${TEST_RUNNER_DEFERRED_SIGNAL} ]] || return 70
    [[ -z ${TEST_RUNNER_DEFERRED_STATUS} ]] || return 70

    TEST_RUNNER_CHILD_SEQUENCE=$((TEST_RUNNER_CHILD_SEQUENCE + 1))
    child_token="${TEST_RUNNER_LOG_DIR}:${slot}:${TEST_RUNNER_CHILD_SEQUENCE}"
    identity_file="${TEST_RUNNER_LOG_DIR}/child-${slot}-${TEST_RUNNER_CHILD_SEQUENCE}.identity"
    [[ ! -e ${identity_file} && ! -L ${identity_file} ]] || return 70

    # Bash may dispatch a trapped signal after the asynchronous command has
    # started but before the following array assignments. Mark that narrow
    # region explicitly: the trap records the first signal, this function
    # registers the child, and only then is normal termination replayed.
    TEST_RUNNER_STARTING_CHILD=true
    if [[ -n ${log_file} ]]; then
        _test_runner_launch_child \
            "${child_token}" "${identity_file}" "${completion_file}" "$@" \
            >"${log_file}" 2>&1 &
    else
        _test_runner_launch_child \
            "${child_token}" "${identity_file}" "${completion_file}" "$@" &
    fi

    child_pid=$!
    # Terminal INT can abort a monitor-mode foreground utility directly into
    # EXIT, bypassing the deferred signal trap. Register wait ownership and
    # same-snapshot parent/start-time authority before the first such utility.
    test_runner_read_active_child_start_time \
        parent_observed_start_time "${child_pid}" "${runner_pid}" || true
    TEST_RUNNER_CHILD_PIDS[slot]=${child_pid}
    TEST_RUNNER_CHILD_PGIDS[slot]=${child_pid}
    TEST_RUNNER_CHILD_COMPLETIONS[slot]=${completion_file}
    TEST_RUNNER_CHILD_TOKENS[slot]=${child_token}
    TEST_RUNNER_CHILD_START_TIMES[slot]=${parent_observed_start_time}

    while :; do
        if test_runner_read_child_identity \
            child_start_time "${identity_file}" "${child_pid}"; then
            break
        else
            command_status=$?
        fi
        if ((command_status != 1)); then
            test_runner_finish_start_transition
            return "${command_status}"
        fi
        [[ ${last_identity_read} == false ]] || break
        if ! test_runner_read_active_child_start_time \
            parent_observed_start_time "${child_pid}" "${runner_pid}"; then
            # Once the launcher is no longer active, its writes are closed.
            # Re-read once so a record observed while still empty or partial
            # cannot turn a successfully launched command into status 70.
            last_identity_read=true
            continue
        fi
        # A fatal request cannot wait for a delayed child-side publication.
        # The same-snapshot PPID/start-time proof safely authenticates the
        # still-direct launcher until normal termination rechecks its identity.
        if [[ -n ${TEST_RUNNER_DEFERRED_SIGNAL} ]]; then
            child_start_time=${parent_observed_start_time}
            break
        fi
        # Bash 5.2 can corrupt function contexts when errexit handles a
        # foreground INT in monitor mode. Guard only the external command;
        # preserve its failure and replay any earlier deferred signal first.
        if sleep 0.001; then
            :
        else
            command_status=$?
            test_runner_finish_start_transition
            return "${command_status}"
        fi
    done

    if [[ -z ${child_start_time} ]]; then
        test_runner_wait_child "${slot}" 2>/dev/null || true
        if rm -f -- "${identity_file}"; then
            :
        else
            command_status=$?
            test_runner_finish_start_transition
            return "${command_status}"
        fi
        test_runner_finish_start_transition
        return 70
    fi
    TEST_RUNNER_CHILD_PIDS[slot]=${child_pid}
    TEST_RUNNER_CHILD_PGIDS[slot]=${child_pid}
    TEST_RUNNER_CHILD_COMPLETIONS[slot]=${completion_file}
    TEST_RUNNER_CHILD_TOKENS[slot]=${child_token}
    TEST_RUNNER_CHILD_START_TIMES[slot]=${child_start_time}
    if rm -f -- "${identity_file}"; then
        :
    else
        command_status=$?
        test_runner_finish_start_transition
        return "${command_status}"
    fi

    test_runner_finish_start_transition
}

# Start one command in a dedicated session and record it in the requested slot.
# When a log path is supplied, stdout and stderr are buffered there so parallel
# completion order cannot scramble the validation output.
test_runner_start_child() {
    (($# >= 3)) || return 2
    local slot=$1
    local log_file=$2
    shift 2

    _test_runner_start_child "${slot}" "${log_file}" '' "$@"
}

# Start a buffered child whose true completion timestamp is recorded separately
# from the later manifest-ordered wait and log replay.
test_runner_start_timed_child() {
    (($# >= 4)) || return 2
    local slot=$1
    local log_file=$2
    local completion_file=$3
    shift 3

    [[ -n ${completion_file} ]] || return 2
    _test_runner_start_child \
        "${slot}" "${log_file}" "${completion_file}" "$@"
}

# Read one completion record into a caller variable.
test_runner_read_completion() {
    (($# == 2)) || return 2
    local completion_file=$1
    local output_name=$2
    local records=''

    if [[ ! -f ${completion_file} || -L ${completion_file} ||
        ! -r ${completion_file} ]]; then
        return 70
    fi
    IFS= read -r -n 20 records <"${completion_file}" || return 70
    [[ ${records} =~ ^(0|[123456789][0123456789]{0,18})$ ]] || return 70
    # Consumers subtract this timestamp in signed shell arithmetic.
    printf -v records '%d' "${records}" 2>/dev/null || return 70
    # The publisher writes exactly one ASCII integer followed by LF.
    cmp -s -- "${completion_file}" - <<<"${records}" || return 70
    printf -v "${output_name}" '%s' "${records}"
}

# Signal zero only observes a group. After authenticated collective KILL no
# member can fork again; zombie-only members then count as stopped. Otherwise
# require ESRCH. An unknown/recycled group never gains signal authority.
test_runner_group_is_quiescent() {
    (($# == 2)) || return 2
    [[ $1 =~ ^[1-9][0-9]*$ ]] || return 1
    python3 -I -B - "$@" <<'PY_RUNNER_GROUP_ABSENT'
import os
import sys

try:
    os.kill(-int(sys.argv[1]), 0)
except ProcessLookupError:
    sys.exit(0)
except (OSError, ValueError, OverflowError):
    sys.exit(1)
if sys.argv[2] == "true":
    try:
        with os.scandir("/proc") as entries:
            for entry in entries:
                if not entry.name.isdigit():
                    continue
                try:
                    with open(f"/proc/{entry.name}/stat", encoding="ascii", errors="replace") as handle:
                        fields = handle.read().rsplit(") ", 1)[1].split()
                except (FileNotFoundError, ProcessLookupError):
                    continue
                if (len(fields) >= 4 and fields[0] not in {"Z", "X"}
                        and fields[2] == sys.argv[1] and fields[3] == sys.argv[1]):
                    sys.exit(1)
    except (OSError, IndexError):
        sys.exit(1)
    sys.exit(0)
sys.exit(1)
PY_RUNNER_GROUP_ABSENT
}

# Wait for one recorded child and release its slot only after group absence.
test_runner_wait_child() {
    (($# == 1)) || return 2
    local slot=$1
    local pid=${TEST_RUNNER_CHILD_PIDS[${slot}]:-}
    local status=0

    [[ -n ${pid} ]] || return 70
    wait "${pid}" || status=$?
    if ! test_runner_group_is_quiescent \
        "${TEST_RUNNER_CHILD_PGIDS[${slot}]:-${pid}}" \
        "${TEST_RUNNER_KILLED_GROUPS[${slot}]:-false}"; then
        ((status != 0)) || status=70
        return "${status}"
    fi
    unset 'TEST_RUNNER_CHILD_PIDS[slot]'
    unset 'TEST_RUNNER_CHILD_PGIDS[slot]'
    unset 'TEST_RUNNER_CHILD_COMPLETIONS[slot]'
    unset 'TEST_RUNNER_CHILD_TOKENS[slot]'
    unset 'TEST_RUNNER_CHILD_START_TIMES[slot]'
    unset 'TEST_RUNNER_KILLED_GROUPS[slot]'
    return "${status}"
}

# Return the first ready slot even if its group remains unconfirmed. Schedulers
# may consume its result only after TEST_RUNNER_CHILD_PIDS releases the slot.
# Timed children publish a completion record before exit. Authenticated process
# identity covers early supervisor failures without trusting a recycled PID.
test_runner_wait_any() {
    (($# == 1)) || return 2
    local output_name=$1
    local ready_slot=''
    local completion_file=''
    local status=0

    ((${#TEST_RUNNER_CHILD_PIDS[@]} > 0)) || return 70
    while :; do
        for ready_slot in "${!TEST_RUNNER_CHILD_PIDS[@]}"; do
            completion_file=${TEST_RUNNER_CHILD_COMPLETIONS[${ready_slot}]:-}
            if [[ -n ${completion_file} &&
                (-e ${completion_file} || -L ${completion_file}) ]] \
                || ! test_runner_slot_has_identity "${ready_slot}"; then
                status=0
                test_runner_wait_child "${ready_slot}" || status=$?
                printf -v "${output_name}" '%s' "${ready_slot}"
                return "${status}"
            fi
        done
        # Callers collect child failures with ||, disabling errexit here. If
        # the shell leaves its INT trap undispatched, preserve the interrupted
        # poll's 130 explicitly instead of starting another poll.
        if sleep 0.01; then
            :
        else
            status=$?
            ((status != 130)) || test_runner_handle_signal INT 130
            return "${status}"
        fi
    done
}

# Supply the slot and child status only after its registration is gone.
# An interrupted collection leaves the caller's mapping and receipt intact.
# Prefer already established failures in manifest order over a later abort.
test_runner_collect_slot() {
    (($# == 3)) || return 2
    local -n recorded_statuses=$3
    local collected_slot='' child_status=0 prior_status
    # shellcheck disable=SC2310 # Inspect ownership separately from the child status.
    test_runner_wait_any collected_slot || child_status=$?
    if [[ -z ${collected_slot} ]]; then
        ((child_status != 0)) || child_status=70
        return "${child_status}"
    fi
    if [[ -n ${TEST_RUNNER_CHILD_PIDS[${collected_slot}]+x} ]]; then
        for prior_status in "${recorded_statuses[@]}"; do
            ((prior_status == 0)) || return "${prior_status}"
        done
        ((child_status != 0)) || child_status=70
        return "${child_status}"
    fi
    printf -v "$1" '%s' "${collected_slot}" || return 70
    printf -v "$2" '%s' "${child_status}" || return 70
}

# Read Linux process start time into a caller variable. The value is stable for
# one PID lifetime and therefore distinguishes a later recycled PID.
test_runner_read_start_time() {
    (($# == 2)) || return 2
    local output_name=$1
    local pid=$2
    local -a stat_record=()
    local start_time=''
    local -a process_fields=()

    [[ ${pid} =~ ^[1-9][0-9]*$ ]] || return 2
    # Linux comm may contain LF. Read the entire NUL-free stat record before splitting.
    # A signal trap can inherit IFS from the read it interrupted. The kernel
    # fields after comm always use spaces, including during cancellation.
    mapfile -d '' -n 1 stat_record 2>/dev/null <"/proc/${pid}/stat" || return 1
    [[ ${stat_record[0]-} == *$'\n' ]] || return 1
    IFS=' ' read -r -a process_fields <<<"${stat_record[0]##*) }" || return 1
    ((${#process_fields[@]} >= 20)) || return 1
    start_time=${process_fields[19]}
    [[ ${start_time} =~ ^[1-9][0-9]*$ ]] || return 1
    printf -v "${output_name}" '%s' "${start_time}"
}

# Read the start time of a still-running direct child in the same /proc snapshot
# that proves its parent. A zombie or externally recycled PID cannot keep child
# registration open or gain fallback signaling authority.
test_runner_read_active_child_start_time() {
    (($# == 3)) || return 2
    local output_name=$1
    local pid=$2
    local expected_parent_pid=$3
    local -a stat_record=()
    local start_time=''
    local -a process_fields=()

    [[ ${pid} =~ ^[1-9][0-9]*$ &&
        ${expected_parent_pid} =~ ^[1-9][0-9]*$ ]] || return 2
    mapfile -d '' -n 1 stat_record 2>/dev/null <"/proc/${pid}/stat" || return 1
    [[ ${stat_record[0]-} == *$'\n' ]] || return 1
    IFS=' ' read -r -a process_fields <<<"${stat_record[0]##*) }" || return 1
    ((${#process_fields[@]} >= 20)) || return 1
    [[ ${process_fields[0]} != Z &&
        ${process_fields[1]} == "${expected_parent_pid}" ]] || return 1
    start_time=${process_fields[19]}
    [[ ${start_time} =~ ^[1-9][0-9]*$ ]] || return 1
    printf -v "${output_name}" '%s' "${start_time}"
}

# Match a live PID to the start time captured immediately after launch.
test_runner_pid_has_start_time() {
    (($# == 2)) || return 2
    local pid=$1
    local expected_start_time=$2
    local observed_start_time=''

    [[ -n ${expected_start_time} ]] || return 1
    test_runner_read_start_time observed_start_time "${pid}" || return 1
    [[ ${observed_start_time} == "${expected_start_time}" ]]
}

# Match a live process to the private token inherited by one runner child.
# This prevents a recycled numeric PID from becoming a signaling authority.
test_runner_pid_has_token() {
    (($# == 2)) || return 2
    local pid=$1
    local expected_token=$2
    local environment_entry=''
    local environment_path="/proc/${pid}/environ"
    local expected_entry="YTDLP_ARIA2_TEST_RUNNER_CHILD_TOKEN=${expected_token}"

    [[ ${pid} =~ ^[1-9][0-9]*$ && -n ${expected_token} ]] || return 2
    [[ -r ${environment_path} ]] || return 1
    while IFS= read -r -d '' environment_entry; do
        if [[ ${environment_entry} == "${expected_entry}" ]]; then
            return 0
        fi
    done 2>/dev/null <"${environment_path}"
    return 1
}

# Match the original child identity to its dedicated session and process group.
# Monitor mode creates a provisional group before the Python session handoff;
# its matching PGID alone must not authorize group delivery during that move.
test_runner_pid_has_group_identity() {
    (($# == 4)) || return 2
    local pid=$1
    local pgid=$2
    local expected_token=$3
    local expected_start_time=$4
    local observed_start_time=''
    local -a stat_record=()
    local -a process_fields=()

    mapfile -d '' -n 1 stat_record 2>/dev/null <"/proc/${pid}/stat" || return 1
    [[ ${stat_record[0]-} == *$'\n' ]] || return 1
    IFS=' ' read -r -a process_fields <<<"${stat_record[0]##*) }" || return 1
    ((${#process_fields[@]} >= 20)) || return 1
    [[ ${process_fields[2]} == "${pgid}" &&
        ${process_fields[3]} == "${pgid}" ]] || return 1
    observed_start_time=${process_fields[19]}
    [[ ${observed_start_time} =~ ^[1-9][0-9]*$ ]] || return 1

    if [[ -n ${expected_start_time} ]]; then
        [[ ${observed_start_time} == "${expected_start_time}" ]] \
            || return 1
        return 0
    fi

    test_runner_pid_has_token "${pid}" "${expected_token}" || return 1
    # Recheck the same numeric PID after reading its environment, so a token
    # from an exited process cannot authenticate a replacement's group fields.
    test_runner_pid_has_group_identity \
        "${pid}" "${pgid}" '' "${observed_start_time}"
}

# Find any inherited-token member that still authenticates a child group after
# its original session leader has exited.
test_runner_group_has_token() {
    (($# == 2)) || return 2
    local pgid=$1
    local expected_token=$2
    local process_dir=''
    local process_pid=''

    [[ ${pgid} =~ ^[1-9][0-9]*$ && -n ${expected_token} ]] || return 2
    if test_runner_pid_has_group_identity \
        "${pgid}" "${pgid}" "${expected_token}" ''; then
        return 0
    fi
    for process_dir in /proc/[0-9]*; do
        [[ -d ${process_dir} ]] || continue
        process_pid=${process_dir##*/}
        [[ ${process_pid} != "${pgid}" ]] || continue
        if test_runner_pid_has_group_identity \
            "${process_pid}" "${pgid}" "${expected_token}" ''; then
            return 0
        fi
    done
    return 1
}

# Return success only while a slot still identifies its original process or
# one same-group descendant that inherited the private token.
test_runner_slot_has_identity() {
    (($# == 1)) || return 2
    local slot=$1
    local pid=${TEST_RUNNER_CHILD_PIDS[${slot}]:-}
    local pgid=${TEST_RUNNER_CHILD_PGIDS[${slot}]:-${pid}}
    local child_token=${TEST_RUNNER_CHILD_TOKENS[${slot}]:-}
    local child_start_time=${TEST_RUNNER_CHILD_START_TIMES[${slot}]:-}

    [[ -n ${pid} && -n ${pgid} ]] || return 1
    test_runner_pid_has_start_time "${pid}" "${child_start_time}" \
        || test_runner_pid_has_token "${pid}" "${child_token}" \
        || test_runner_group_has_token "${pgid}" "${child_token}"
}

# Reap slots whose authenticated process identity has disappeared before any
# fatal-signal path considers numeric PIDs or process groups.
test_runner_release_inactive_children() {
    local slot=''

    for slot in "${!TEST_RUNNER_CHILD_PIDS[@]}"; do
        if ! test_runner_slot_has_identity "${slot}"; then
            test_runner_wait_child "${slot}" 2>/dev/null || true
        fi
    done
}

# Signal one slot only after the inherited token authenticates the current
# process-group or direct-child identity.
test_runner_signal_slot() {
    (($# == 2)) || return 2
    local slot=$1
    local signal_name=$2
    local pid=${TEST_RUNNER_CHILD_PIDS[${slot}]:-}
    local pgid=${TEST_RUNNER_CHILD_PGIDS[${slot}]:-${pid}}
    local child_token=${TEST_RUNNER_CHILD_TOKENS[${slot}]:-}
    local child_start_time=${TEST_RUNNER_CHILD_START_TIMES[${slot}]:-}
    local signal_target=''

    [[ -n ${pid} && -n ${pgid} ]] || return 1
    if test_runner_pid_has_group_identity \
        "${pid}" "${pgid}" "${child_token}" "${child_start_time}"; then
        signal_target=-${pgid}
    elif test_runner_pid_has_start_time "${pid}" "${child_start_time}" \
        || test_runner_pid_has_token "${pid}" "${child_token}"; then
        # A live registered launcher already provides direct-child authority.
        # Its blocked signal survives the session handoff; scanning unrelated
        # processes for orphaned group members would only delay this delivery.
        signal_target=${pid}
    elif test_runner_group_has_token "${pgid}" "${child_token}"; then
        signal_target=-${pgid}
    else
        return 1
    fi
    kill "-${signal_name}" -- "${signal_target}" 2>/dev/null || return
    if [[ ${signal_name} == KILL && ${signal_target} == -* ]]; then
        TEST_RUNNER_KILLED_GROUPS[slot]=true
    fi
}

# Signal every active child session, wait once for the shared grace period,
# then escalate remaining process groups to KILL and reap direct children.
test_runner_terminate_children() {
    (($# == 1)) || return 2
    local signal_name=$1
    local slot
    local poll_attempt

    test_runner_release_inactive_children

    for slot in "${!TEST_RUNNER_CHILD_PIDS[@]}"; do
        # Signal the authenticated launcher even during its private-session
        # handoff. Waiting for that handoff makes cancellation depend on startup
        # scheduling, although direct-child authority is already available.
        test_runner_signal_slot "${slot}" "${signal_name}" || true
    done

    for ((poll_attempt = 0; poll_attempt < TEST_RUNNER_TERMINATION_POLL_ATTEMPTS; poll_attempt++)); do
        test_runner_release_inactive_children
        ((${#TEST_RUNNER_CHILD_PIDS[@]} > 0)) || break
        sleep 0.1
    done

    for slot in "${!TEST_RUNNER_CHILD_PIDS[@]}"; do
        test_runner_signal_slot "${slot}" KILL || true
        test_runner_wait_child "${slot}" 2>/dev/null || true
    done
}

# Finish active supervision with the requested signal (TERM by default), then
# remove only the runner-owned scratch directory.
# The signal is optional: standalone callers use TERM, while runner EXIT
# handlers pass INT to preserve terminal cancellation on status 130.
# shellcheck disable=SC2120
test_runner_cleanup() {
    local signal_name=${1:-TERM}
    local removal_status=0
    local state

    if ((${#TEST_RUNNER_CHILD_PIDS[@]} > 0)); then
        test_runner_terminate_children "${signal_name}" || true
    fi
    if ((${#TEST_RUNNER_CHILD_PIDS[@]} > 0)); then
        (printf '%s\n' 'Warning: preserving runner logs while child-group shutdown remains unconfirmed.' >&2) || :
        return 0
    fi

    if [[ -n ${TEST_RUNNER_LOG_DIR} ]]; then
        if [[ -z ${TEST_RUNNER_LOG_IDENTITY} ]]; then
            (printf '%s\n' 'Error: runner log directory identity is unavailable.' >&2) || :
            return 70
        fi
        state=$(_test_runner_log_state "${TEST_RUNNER_LOG_DIR}" "${TEST_RUNNER_LOG_IDENTITY}") || return 70
        if [[ ${state} != absent ]]; then
            rm -rf -- "${TEST_RUNNER_LOG_DIR}" || removal_status=$?
            if ((removal_status != 0)); then
                (printf 'Error: unable to remove runner log directory (rm status %d).\n' "${removal_status}" >&2) || :
                return 70
            fi
            state=$(_test_runner_log_state "${TEST_RUNNER_LOG_DIR}" "${TEST_RUNNER_LOG_IDENTITY}") || return 70
            if [[ ${state} != absent ]]; then
                (printf '%s\n' 'Error: runner log directory remains after cleanup.' >&2) || :
                return 70
            fi
        fi
    fi
    TEST_RUNNER_LOG_DIR=''
    TEST_RUNNER_LOG_IDENTITY=''
    TEST_RUNNER_CHILD_TOKENS=()
    TEST_RUNNER_CHILD_START_TIMES=()
    TEST_RUNNER_KILLED_GROUPS=()
    TEST_RUNNER_CHILD_SEQUENCE=0
    TEST_RUNNER_STARTING_CHILD=false
    TEST_RUNNER_DEFERRED_SIGNAL=''
    TEST_RUNNER_DEFERRED_STATUS=''
}

# EXIT retains an earlier application or signal status. A cleanup failure
# becomes the verdict only when the rest of the run succeeded.
test_runner_exit_cleanup() {
    local status=$?
    local signal_name=TERM

    trap '' HUP INT TERM
    trap - EXIT
    ((status != 130)) || signal_name=INT
    # Cleanup reports its own error and explicitly handles child and rm status.
    # shellcheck disable=SC2310
    if [[ ${TEST_RUNNER_SIGNAL_CLEANUP_ATTEMPTED} == false ]] && ! test_runner_cleanup "${signal_name}"; then
        ((status != 0)) || status=70
    fi
    exit "${status}"
}

# Complete non-reentrant child cleanup and preserve the conventional signal
# exit status selected by the caller.
test_runner_handle_signal() {
    (($# == 2)) || return 2
    local signal_name=$1
    local exit_status=$2
    local frame

    # Bash can dispatch another signal after entering this handler and before
    # it records the first request or ignores the remaining signals.
    for frame in "${FUNCNAME[@]:1}"; do
        if builtin test "${frame}" = test_runner_handle_signal; then
            return 0
        fi
    done

    # Once a signal has been deferred, it remains authoritative even if child
    # registration has just transitioned to its completed state. This also
    # protects the few commands needed to install the non-reentrant trap guard
    # before replay.
    if [[ -n ${TEST_RUNNER_DEFERRED_SIGNAL} ]]; then
        return 0
    fi
    if [[ ${TEST_RUNNER_STARTING_CHILD} == true ]]; then
        TEST_RUNNER_DEFERRED_SIGNAL=${signal_name}
        TEST_RUNNER_DEFERRED_STATUS=${exit_status}
        return 0
    fi

    trap '' HUP INT TERM
    test_runner_terminate_children "${signal_name}" || true
    # The selected signal status remains primary if cleanup also reports an error.
    # shellcheck disable=SC2310
    test_runner_cleanup || true
    TEST_RUNNER_SIGNAL_CLEANUP_ATTEMPTED=true
    exit "${exit_status}"
}
