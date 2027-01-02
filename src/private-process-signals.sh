#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : src/private-process-signals.sh
# Purpose     : Observe process groups and signal verified process identities.
# ==============================================================================

# A failed procfs read can race with a normal exit. Only ENOENT on the
# member directory confirms disappearance. Keep all other cases supervised.
process_directory_is_absent() {
    (($# == 1)) || return 1
    local absent=''
    absent=$(
        python3 -I -S -B - "$1" 2>/dev/null <<'PY_PROCESS_ABSENCE'
import os
import sys

try:
    os.lstat(sys.argv[1])
except FileNotFoundError:
    print(1)
except OSError:
    raise SystemExit(1) from None
PY_PROCESS_ABSENCE
    ) || return 1
    [[ ${absent} == 1 ]]
}

# A live or uncertain worker returns 0, a terminal or absent one returns 1.
# A verified replacement returns 2, without authorizing a signal to it.
worker_pid_is_running() {
    (($# == 2 || $# == 3)) || return 0
    [[ $1 == engine || $1 == gui ]] || return 0
    local pid=$2 expected_start=${3-} || return 0
    local -a stat_record=() fields=() || return 0

    [[ ${pid} =~ ^[1-9][0-9]*$ ]] || return 1
    # A refused probe can still leave a readable current or recycled PID.
    if ! kill -0 -- "${pid}" 2>/dev/null && [[ ! -d /proc/${pid} ]]; then
        # shellcheck disable=SC2310 # Uncertainty must retain the worker.
        process_directory_is_absent "/proc/${pid}" || return 0
        return 1
    fi

    [[ -r /proc/${pid}/stat ]] || return 0
    # Linux comm may contain LF. Read the entire NUL-free stat record before splitting.
    if ! { mapfile -d '' -n 1 stat_record <"/proc/${pid}/stat"; } 2>/dev/null \
        || [[ ${stat_record[0]-} != "${pid} ("*") "*$'\n' ]]; then
        return 0
    fi
    IFS=' ' read -r -a fields <<<"${stat_record[0]##*) }" || return 0
    [[ ${fields[19]-} =~ ^[1-9][0-9]*$ ]] || return 0
    if [[ -n ${expected_start} && ${fields[19]} != "${expected_start}" ]]; then
        [[ ${expected_start} =~ ^[1-9][0-9]*$ ]] || return 0
        # Bash may also own the wait record of another direct child in the GUI.
        if [[ $1 == gui ]]; then
            [[ ${fields[1]} =~ ^(0|[1-9][0-9]*)$ && ${fields[1]} != "${BASHPID}" ]] || return 0
        fi
        return 2
    fi
    [[ ${fields[0]} != Z && ${fields[0]} != X ]]
}

# Collect a child whose session is already quiescent. Success lets the
# caller drop its record. A trapped signal can interrupt wait with the same
# status as a terminated child, so only the reported PID proves collection.
collect_quiescent_child() {
    (($# == 4)) || return 1
    local pid=$1 replaced=$2 status_variable=$3 absence_probe=$4 || return 1
    local completed_pid wait_status=0 || return 1

    wait -p completed_pid "${pid}" 2>/dev/null || wait_status=$?
    if [[ ${completed_pid:-} == "${pid}" ]]; then
        # Keep the first status. The PID is reusable even if storage fails.
        # Both callers report an empty status as a failure.
        [[ -n ${!status_variable} ]] || printf -v "${status_variable}" '%s' "${wait_status}" || :
        return 0
    fi
    [[ ! -v completed_pid && ${wait_status} == 127 ]] || return 1
    # Without a result or a proven replacement, only confirmed absence
    # releases the record. The caller keeps its own failure or cancellation.
    # Each launcher supplies its own fixed probe to preserve its diagnostics.
    [[ ${replaced} == true ]] || "${absence_probe}" "/proc/${pid}"
}

# Both readers must reject failed local declarations. A caller's readonly
# variable could otherwise substitute its value for an observed field.
# Publish the start time only after checking the whole session-leader record.
# The caller selects which process names it can accept without a parent.
read_session_leader_start() {
    (($# == 5)) || return 2
    [[ $5 == any || $5 == single-line-without-parent ]] || return 2
    local pid=$1 expected_parent=$2 output_variable=$3 allow_zombie=$4 || return 1
    local -a stat_record=() process_fields=() || return 1

    # A negative kill target is trusted only after proving the complete Linux
    # session-leader identity that was adopted from the current worker tree.
    [[ ${pid} =~ ^[1-9][0-9]*$ ]] || return 1
    [[ -r /proc/${pid}/stat ]] || return 1
    if ! { mapfile -d '' -n 1 stat_record <"/proc/${pid}/stat"; } 2>/dev/null \
        || [[ ${stat_record[0]-} != "${pid} ("*") "*$'\n' ]]; then
        return 1
    fi
    [[ $5 == any || -n ${expected_parent} || ${stat_record[0]%$'\n'} != *$'\n'* ]] || return 1
    IFS=' ' read -r -a process_fields <<<"${stat_record[0]##*) }" || return 1
    ((${#process_fields[@]} > 19)) || return 1
    local process_state=${process_fields[0]} process_parent=${process_fields[1]} \
        process_group=${process_fields[2]} process_session=${process_fields[3]} \
        process_start_time=${process_fields[19]} || return 1

    [[ ${process_state} != X ]] || return 1
    [[ ${allow_zombie} == true || ${process_state} != Z ]] || return 1
    [[ ${process_group} == "${pid}" && ${process_session} == "${pid}" ]] \
        || return 1
    [[ -z ${expected_parent} || ${process_parent} == "${expected_parent}" ]] \
        || return 1
    [[ ${process_start_time} =~ ^[1-9][0-9]*$ ]] || return 1
    kill -0 -- "-${pid}" 2>/dev/null || return 1
    printf -v "${output_variable}" '%s' "${process_start_time}" || return 1
    return 0
}

# Read one child generation. The GUI probes its worker before publishing
# the start time or session ID. Dialogs and the monitor use stat alone.
read_direct_child_start() {
    (($# == 5 || $# == 6)) || return 2
    [[ $1 == stat || $1 == probe ]] || return 2
    local pid=$2 expected_parent=$3 output_variable=$4 allow_zombie=$5 || return 1
    local -a stat_record=() process_fields=() || return 1

    [[ ${pid} =~ ^[1-9][0-9]*$ && ${expected_parent} =~ ^[1-9][0-9]*$ ]] \
        || return 1
    [[ -r /proc/${pid}/stat ]] || return 1
    if ! { mapfile -d '' -n 1 stat_record <"/proc/${pid}/stat"; } 2>/dev/null \
        || [[ ${stat_record[0]-} != "${pid} ("*") "*$'\n' ]]; then
        return 1
    fi
    IFS=' ' read -r -a process_fields <<<"${stat_record[0]##*) }" || return 1
    ((${#process_fields[@]} > 19)) || return 1
    local process_state=${process_fields[0]} process_parent=${process_fields[1]} \
        process_start_time=${process_fields[19]} || return 1

    [[ ${process_parent} == "${expected_parent}" && ${process_state} != X ]] || return 1
    [[ ${allow_zombie} == true || ${process_state} != Z ]] || return 1
    [[ ${process_start_time} =~ ^[1-9][0-9]*$ ]] || return 1
    if [[ $1 == probe ]]; then
        kill -0 -- "${pid}" 2>/dev/null || return 1
    fi
    if (($# == 6)); then
        [[ ${process_fields[3]} =~ ^[1-9][0-9]*$ ]] || return 1
        printf -v "$6" '%s' "${process_fields[3]}" || return 1
    fi
    printf -v "${output_variable}" '%s' "${process_start_time}" || return 1
    return 0
}

# Requests return 75 only before delivery or on a refused send.
# Other failures (including close after delivery) must not trigger a retry.
signal_owned_process() {
    python3 -I -S -B - "$@" <<'PY_SIGNAL_OWNED'
import os
from pathlib import Path
import signal
import sys

if len(sys.argv) not in (5, 6):
    sys.exit(1)
pid, start, session, name, *scope = sys.argv[1:]
if scope and (scope != ['group'] or name not in ('HUP', 'INT', 'TERM') or pid != session):
    sys.exit(1)
refused = 75
descriptor = None
try:
    descriptor = os.pidfd_open(int(pid))
    record = Path(f'/proc/{pid}/stat').read_text(encoding='ascii', errors='surrogateescape', newline='')
    if not record.startswith(f'{pid} (') or not record.endswith('\n'):
        sys.exit(refused)
    fields = record.rsplit(') ', 1)[1].split()
    if fields[19] != start or fields[3] != session or (scope and fields[2] != pid):
        sys.exit(refused)
    signum = getattr(signal, 'SIG' + name)
    if scope:
        # Linux UAPI <linux/pidfd.h> PIDFD_SIGNAL_PROCESS_GROUP.
        signal.pidfd_send_signal(descriptor, signum, None, 1 << 2)
    else:
        signal.pidfd_send_signal(descriptor, signum)
except (AttributeError, OSError, ValueError, IndexError):
    sys.exit(refused)
finally:
    if descriptor is not None:
        primary = sys.exception()
        try:
            os.close(descriptor)
        except OSError as error:
            if primary is None:
                sys.exit(1)
            primary.add_note(f'pidfd close failed (errno {error.errno})')
PY_SIGNAL_OWNED
}

# Keep an authenticated parent frozen while its same-session children stop.
# pidfds pin delivery; a child in a private SID keeps its supervisor alive.
escalate_owned_process() {
    python3 -I -S -B - "$@" <<'PY_ESCALATE_OWNED'
import os
from pathlib import Path
import signal
import sys
import time

def process_paths():
    """An explicit directory scan must fail, rather than silently match nothing."""
    paths = [entry / 'stat' for entry in Path('/proc').iterdir()
             if entry.name.isdecimal()]
    if Path(f'/proc/{os.getpid()}/stat') not in paths:
        raise OSError('incomplete process inventory')
    return paths


def process_stat(path):
    record = path.read_text(encoding='ascii', errors='surrogateescape', newline='')
    if not record.startswith(f'{path.parent.name} (') or not record.endswith('\n'):
        raise OSError('incomplete process identity')
    return record.rsplit(') ', 1)[1].split()


def process_quiescent(pid, start):
    """A zombie thread-group leader can still have running sibling threads."""
    previous = None
    for attempt in (0, 1):
        fields = process_stat(Path(f'/proc/{pid}/stat'))
        if not fields[19].isdecimal() or fields[19] != str(start) or fields[0] not in ('Z', 'X'):
            return False
        tasks = set()
        for task in Path(f'/proc/{pid}/task').iterdir():
            row = process_stat(task / 'stat')
            if row[0] not in ('Z', 'X') or not row[19].isdecimal():
                return False
            tasks.add((task.name, row[19]))
        if not tasks or (attempt and tasks != previous):
            return False
        previous = tasks
    return True


def process_fields(pid):
    fields = process_stat(Path(f'/proc/{pid}/stat'))
    # int() also accepts signs and digit separators. Only decimal procfs
    # fields can establish parentage, session membership or generation.
    if not (fields[1].isdecimal() and fields[3].isdecimal() and fields[19].isdecimal()):
        raise OSError('invalid process identity')
    return fields


def frozen_children(pid):
    previous_tasks = None
    children = set()
    for observation in range(2):
        tasks = set()
        for task in Path(f'/proc/{pid}/task').iterdir():
            fields = process_stat(task / 'stat')
            if not fields[19].isdecimal():
                raise OSError('invalid thread start time')
            if fields[0] not in ('T', 't', 'Z', 'X'):
                raise ValueError('thread is not stopped')
            tasks.add((task.name, fields[19]))
            # Children belong to the thread that created them. A frozen parent
            # cannot create another thread or child between inspection and KILL.
            # procfs terminates each PID with a space. Never signal a prefix.
            entries = (task / 'children').read_text(encoding='ascii').split(' ')
            if entries.pop() or any(not item.isdecimal() or item.startswith('0') for item in entries):
                raise OSError('incomplete child identity')
            children.update(map(int, entries))
        if not tasks or (observation and tasks != previous_tasks):
            raise ValueError('thread inventory changed')
        previous_tasks = tasks
    return children


def other_session_members_quiescent(pid, session):
    target_name = str(pid)
    previous = None
    for observation in range(2):
        members = set()
        for path in process_paths():
            if path.parent.name == target_name:
                continue
            try:
                fields = process_stat(path)
            except FileNotFoundError:
                continue
            if len(fields) <= 19 or not fields[3].isdecimal():
                raise OSError('invalid process session')
            if int(fields[3]) == session:
                if not process_quiescent(path.parent.name, fields[19]):
                    return False
                members.add((path, fields[19]))
        if observation and members != previous:
            return False
        previous = members
    return True


def retire(pid, expected_start, expected_session, parent=None):
    """An accepted KILL does not prove exit. Callers must observe the process again."""
    descriptor = os.pidfd_open(pid)
    stopped = False

    def identity():
        fields = process_fields(pid)
        if int(fields[19]) != expected_start or int(fields[3]) != expected_session:
            raise ValueError('identity changed')
        if parent is not None and int(fields[1]) != parent:
            raise ValueError('parent changed')
        return fields[0]

    try:
        if identity() in ('Z', 'X') and process_quiescent(pid, expected_start):
            return
        signal.pidfd_send_signal(descriptor, signal.SIGSTOP)
        stopped = True
        deadline = time.monotonic() + .05
        while True:
            state = identity()
            if state in ('T', 't', 'Z', 'X'):
                try:
                    children = frozen_children(pid)
                    break
                except ValueError:
                    # A dead main thread stays Z while its siblings finish the
                    # group stop. Use the same original stop deadline for them.
                    if time.monotonic() >= deadline:
                        raise
            if time.monotonic() >= deadline:
                return
            time.sleep(.005)
        for child in children:
            try:
                fields = process_fields(child)
            except FileNotFoundError:
                continue
            if int(fields[1]) != pid:
                raise ValueError('unexpected child parent')
            if int(fields[3]) != expected_session:
                # A timed helper pins a different SID even after its direct
                # child becomes a zombie. Only that helper can finish its wait.
                return
            if not process_quiescent(child, fields[19]):
                # Keep this parent frozen: otherwise a startup wrapper can
                # recreate a sleep between two outer escalation attempts.
                retire(child, int(fields[19]), expected_session, parent=pid)
        if children:
            for child in frozen_children(pid):
                try:
                    fields = process_fields(child)
                except FileNotFoundError:
                    continue
                if int(fields[1]) != pid or int(fields[3]) != expected_session or not process_quiescent(child, fields[19]):
                    return
        if pid == expected_session and not other_session_members_quiescent(pid, expected_session):
            return
        signal.pidfd_send_signal(descriptor, signal.SIGKILL)
        stopped = False
    finally:
        try:
            if stopped:
                # A timed helper interprets CONT as force only after its first
                # graceful request; ordinary parents are simply allowed to resume.
                signal.pidfd_send_signal(descriptor, signal.SIGCONT)
        except OSError:
            pass
        finally:
            primary = sys.exception()
            try:
                os.close(descriptor)
            except OSError as error:
                if primary is None:
                    raise
                primary.add_note(f'pidfd close failed (errno {error.errno})')


try:
    pid, start, session = map(int, sys.argv[1:])
    retire(pid, start, session)
except (AttributeError, OSError, ValueError, IndexError, RecursionError):
    sys.exit(1)
PY_ESCALATE_OWNED
}

# ESRCH permits empty inventories but does not prove session exit.
# An incomplete observation vetoes cleanup. Signal zero grants no authority
# to send a real signal to a possibly recycled group.
process_group_is_absent() {
    (($# == 1)) || return 1
    [[ $1 =~ ^[123456789][0123456789]*$ ]] || return 1
    python3 -I -S -B - "$1" <<'PY_GROUP_ABSENT'
import os
from pathlib import Path
import sys

def process_paths():
    """An explicit directory scan must fail, rather than silently match nothing."""
    paths = [entry / 'stat' for entry in Path('/proc').iterdir()
             if entry.name.isdecimal()]
    if Path(f'/proc/{os.getpid()}/stat') not in paths:
        raise OSError('incomplete process inventory')
    return paths


def process_stat(path):
    record = path.read_text(encoding='ascii', errors='surrogateescape', newline='')
    if not record.startswith(f'{path.parent.name} (') or not record.endswith('\n'):
        raise OSError('incomplete process identity')
    return record.rsplit(') ', 1)[1].split()


def process_quiescent(pid, start):
    """A zombie thread-group leader can still have running sibling threads."""
    previous = None
    for attempt in (0, 1):
        fields = process_stat(Path(f'/proc/{pid}/stat'))
        if not fields[19].isdecimal() or fields[19] != str(start) or fields[0] not in ('Z', 'X'):
            return False
        tasks = set()
        for task in Path(f'/proc/{pid}/task').iterdir():
            row = process_stat(task / 'stat')
            if row[0] not in ('Z', 'X') or not row[19].isdecimal():
                return False
            tasks.add((task.name, row[19]))
        if not tasks or (attempt and tasks != previous):
            return False
        previous = tasks
    return True


def group_member(fields, number):
    # Check both identities before matching either. A short row or an
    # ambiguous foreign group cannot establish that cleanup is safe.
    if len(fields) <= 19:
        raise ValueError('incomplete process identity')
    identities = fields[2:4]
    for identity in identities:
        if not identity.isdecimal() or (identity != '0' and identity.startswith('0')):
            raise ValueError('invalid process group or session')
    return str(number) in identities


def quiescent_members(number):
    members = []
    for path in process_paths():
        try:
            fields = process_stat(path)
        except FileNotFoundError:
            continue
        if group_member(fields, number):
            if not process_quiescent(path.parent.name, fields[19]):
                sys.exit(1)
            members.append((path, fields[19]))
    return members


number = int(sys.argv[1])
# A missing process group can still have live members in other groups of this session.
group_missing = False
try:
    os.kill(-number, 0)
except ProcessLookupError:
    group_missing = True
except OSError:
    sys.exit(1)
# An orphaned zombie still makes kill(0) succeed, but owns no live descriptor
# and cannot create a new child. Require a complete observation and revalidate
# the positive zombie witnesses instead of waiting for an external reaper.
try:
    zombies = quiescent_members(number)
    if not zombies and not group_missing:
        sys.exit(1)
    # A member can fork after the first /proc enumeration and then become a
    # zombie. A second complete inventory must match before witnesses grant
    # quiescence; checking only the previously enumerated PIDs misses that child.
    repeated = quiescent_members(number)
    if set(repeated) != set(zombies):
        sys.exit(1)
    for path, start in zombies:
        try:
            fields = process_stat(path)
        except FileNotFoundError:
            continue
        if not group_member(fields, number) or fields[19] != start or not process_quiescent(path.parent.name, start):
            sys.exit(1)
except (OSError, ValueError, IndexError):
    sys.exit(1)
sys.exit(0)
PY_GROUP_ABSENT
}

# A zombie leader can retain live sibling threads and their shared FDs.
process_threads_are_quiescent() {
    local pid=$1 expected_start=$2 task_id task_path task_observation || return 1
    local tasks="" previous_tasks="" || return 1
    local -a fields=() task_stat=() task_paths=() || return 1

    for task_observation in 1 2; do
        tasks=""
        # A disappearing task list must veto cleanup even under failglob.
        compgen -V task_paths -G "/proc/${pid}/task/[0-9]*" || return 1
        for task_path in "${task_paths[@]}"; do
            task_id=${task_path##*/}
            task_path+=/stat
            { mapfile -d '' -n 1 task_stat <"${task_path}"; } 2>/dev/null || return 1
            [[ ${task_stat[0]-} == "${task_id} ("*") "*$'\n' ]] || return 1
            IFS=' ' read -r -a fields <<<"${task_stat[0]##*) }" || return 1
            ((${#fields[@]} > 19)) || return 1
            [[ ${fields[19]} =~ ^[0123456789]+$ ]] || return 1
            [[ ${fields[0]} == Z || ${fields[0]} == X ]] || return 1
            tasks+="${task_id}:${fields[19]}/"
        done
        [[ -n ${tasks} ]] || return 1
        [[ ${task_observation} != 2 || ${tasks} == "${previous_tasks}" ]] || return 1
        previous_tasks=${tasks}
    done
    { mapfile -d '' -n 1 task_stat <"/proc/${pid}/stat"; } 2>/dev/null || return 1
    [[ ${task_stat[0]-} == "${pid} ("*") "*$'\n' ]] || return 1
    IFS=' ' read -r -a fields <<<"${task_stat[0]##*) }" || return 1
    [[ ${fields[19]:-} == "${expected_start}" ]]
}

# A member may fork after glob expansion and become a zombie before its
# stat is read. Require two complete, equal and quiescent inventories.
# The GUI treats a directory without a stat file as uncertain. The engine
# lists only stat files. Callers validate the session ID.
session_is_quiescent() {
    (($# == 2)) || return 1
    local role=$1 session_id=$2 listed_suffix='' || return 1
    local observation process_dir members previous_members='' inventory_self_seen || return 1
    local -a process_stat=() process_fields=() || return 1

    case ${role} in
        engine) listed_suffix=/stat ;;
        gui) ;;
        *) return 1 ;;
    esac
    for observation in 1 2; do
        members=''
        inventory_self_seen=false
        for process_dir in /proc/[0-9]*"${listed_suffix}"; do
            process_dir=${process_dir%/stat}
            if [[ ${process_dir} == /proc/"${BASHPID}" ]]; then
                inventory_self_seen=true
            elif ! { mapfile -d '' -n 1 process_stat <"${process_dir}/stat"; } 2>/dev/null \
                || [[ ${process_stat[0]-} != *$'\n' ]]; then
                [[ ! -d ${process_dir} ]] || return 1
                # shellcheck disable=SC2310 # An uncertain lookup vetoes cleanup.
                process_directory_is_absent "${process_dir}" || return 1
            else
                IFS=' ' read -r -a process_fields <<<"${process_stat[0]##*) }" || return 1
                ((${#process_fields[@]} > 19)) || return 1
                # The pattern matches invalid SIDs (empty, padded or containing non-digits).
                [[ ${process_fields[3]} != @(""|0?*|*[!0123456789]*) ]] || return 1
                [[ ${process_stat[0]} == "${process_dir##*/} ("*") "* ]] || return 1
                if [[ ${process_fields[3]} == "${session_id}" ]]; then
                    [[ ${process_fields[19]} =~ ^[0123456789]+$ ]] || return 1
                    [[ ${process_fields[0]} == Z || ${process_fields[0]} == X ]] || return 1
                    # shellcheck disable=SC2310 # A zombie main thread can have living siblings.
                    process_threads_are_quiescent "${process_dir##*/}" "${process_fields[19]}" || return 1
                    members+="${process_dir}:${process_fields[19]} "
                fi
            fi
        done
        [[ ${inventory_self_seen} == true ]] || return 1
        if [[ ${observation} == 1 ]]; then
            previous_members=${members}
        elif [[ ${members} != "${previous_members}" ]]; then
            return 1
        fi
    done
    return 0
}
