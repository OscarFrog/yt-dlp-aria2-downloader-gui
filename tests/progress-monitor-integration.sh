#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/progress-monitor-integration.sh
# Purpose     : Validate progress parsing, weighting and completion semantics.
# ==============================================================================

set -euo pipefail

PROJECT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
readonly PROJECT_DIR
# shellcheck disable=SC1090
source "${PROJECT_DIR}/tests/lib/assert.sh"
# shellcheck disable=SC1090 # Use the project-owned child absence check before wait.
source "${PROJECT_DIR}/src/private-process-signals.sh"

for required_command in awk bash cmp grep head mkdir mkfifo mktemp mv python3 rm sed sleep stat tail timeout tr wc; do
    require_test_command "${required_command}"
done

readonly MONITOR="${PROJECT_DIR}/src/progress-monitor.sh"
assert_readable_file "${MONITOR}" 'progress monitor'

read_monitor_integer_constant() {
    local name=$1
    local value=''

    [[ ${name} =~ ^[A-Z][A-Z0-9_]*$ ]] \
        || fail "invalid progress-monitor constant name: ${name}"
    value=$(
        sed -n \
            "s/^[[:space:]]*readonly ${name}=\\([0-9][0-9]*\\)$/\\1/p" \
            "${MONITOR}"
    ) || return "$?"
    [[ ${value} =~ ^[0-9]+$ ]] \
        || fail "unable to read one integer progress-monitor constant: ${name}"
    printf '%d' "$((10#${value}))"
}

map_download_to_zenity() {
    local download_percent=$1

    printf '%d' "$((\
    DOWNLOAD_START_VALUE + \
    download_percent * (DOWNLOAD_END_VALUE - DOWNLOAD_START_VALUE) / 100))"
}

DOWNLOAD_START_VALUE=$(read_monitor_integer_constant DOWNLOAD_START)
readonly DOWNLOAD_START_VALUE
DOWNLOAD_END_VALUE=$(read_monitor_integer_constant DOWNLOAD_END)
readonly DOWNLOAD_END_VALUE
VIDEO_FALLBACK_WEIGHT_VALUE=$(
    read_monitor_integer_constant VIDEO_STREAM_FALLBACK_WEIGHT
)
readonly VIDEO_FALLBACK_WEIGHT_VALUE
AUDIO_FALLBACK_WEIGHT_VALUE=$(
    read_monitor_integer_constant AUDIO_STREAM_FALLBACK_WEIGHT
)
readonly AUDIO_FALLBACK_WEIGHT_VALUE
assert_equals '100' \
    "$((VIDEO_FALLBACK_WEIGHT_VALUE + AUDIO_FALLBACK_WEIGHT_VALUE))" \
    'video/audio fallback weights form one complete download phase'

TEST_ROOT=$(mktemp -d)
readonly TEST_ROOT
trap 'rm -rf -- "${TEST_ROOT}" || true' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# Most scenarios validate parsing/state transitions rather than the production
# 400 ms idle-poll cadence. Exercise those scenarios against an otherwise
# identical temporary copy with a shorter poll interval. The busy-loop/rate
# control below still uses the unmodified production monitor.
FAST_MONITOR="${TEST_ROOT}/progress-monitor-fast.sh"
readonly FAST_MONITOR

# grep -c may publish a partial count on a read failure. The zero-match
# status supplies zero independently of any bytes written in that case.
count_progress_lines() {
    local output_name=$1
    local mode=$2
    local pattern=$3
    local file=$4
    local observed=''
    local status=0

    observed=$(grep "${mode}" -- "${pattern}" "${file}") || status=$?
    case ${status} in
        0)
            [[ ${observed} =~ ^(0|[1-9][0-9]*)$ ]] \
                || test_error 'grep returned an invalid line count.'
            ;;
        1) observed=0 ;;
        *) test_error "grep failed with status ${status} while counting progress lines." ;;
    esac
    printf -v "${output_name}" '%s' "${observed}"
}

fast_poll_count=0
short_poll_count_before=0
fast_poll_count_after=0
short_poll_count_after=0
readonly POLL_SUFFIX='3<&- 0<>/dev/null 1>&0 2>&0 || {'
count_progress_lines fast_poll_count -Fxc "            sleep 0.4 ${POLL_SUFFIX}" "${MONITOR}"
assert_equals '1' "${fast_poll_count}" \
    'production progress monitor has one expected idle-poll sleep'

count_progress_lines short_poll_count_before -Fxc "            sleep 0.05 ${POLL_SUFFIX}" "${MONITOR}"

sed \
    's#^            sleep 0[.]4 \('"${POLL_SUFFIX}"'\)$#            sleep 0.05 \1#' \
    "${MONITOR}" >"${FAST_MONITOR}"

count_progress_lines fast_poll_count_after -Fxc "            sleep 0.4 ${POLL_SUFFIX}" "${FAST_MONITOR}"
count_progress_lines short_poll_count_after -Fxc "            sleep 0.05 ${POLL_SUFFIX}" "${FAST_MONITOR}"

assert_equals '0' "${fast_poll_count_after}" \
    'fast progress monitor contains no production idle-poll sleep'
assert_equals "$((short_poll_count_before + 1))" "${short_poll_count_after}" \
    'fast progress monitor changes exactly one idle-poll sleep'

bash -n "${FAST_MONITOR}" \
    || fail 'generated fast progress monitor is not valid Bash'

# Per-scenario state shared by start_scenario and finish_*.
SCENARIO_DIR=''
LOG_FILE=''
RESULT_FILE=''
CAPTURE_FILE=''
ACTIVE_WORKER=''
ACTIVE_MONITOR=''
WAITED_PROCESS_STATUS=''

process_is_running() {
    local pid=$1
    local -a stat_record=()
    local process_state=''

    [[ ${pid} =~ ^[1-9][0-9]*$ ]] || return 1
    if ! kill -0 -- "${pid}" 2>/dev/null && [[ ! -d /proc/${pid} ]]; then
        # shellcheck disable=SC2310 # Uncertainty must retain the worker.
        process_directory_is_absent "/proc/${pid}" || return 0
        return 1
    fi
    [[ -r /proc/${pid}/stat ]] || return 0
    if ! { mapfile -d '' -n 1 stat_record <"/proc/${pid}/stat"; } 2>/dev/null \
        || [[ ${stat_record[0]-} != "${pid} ("*") "*$'\n' ]]; then
        return 0
    fi
    process_state=${stat_record[0]##*) }
    process_state=${process_state%% *}
    [[ ${process_state} != Z && ${process_state} != X ]] || return 1
    return 0
}

# Reap a direct child in this shell. A clock fault still permits one last
# liveness check. Its status and the child's wait result are independent.
poll_child_exit() {
    local pid=$1 attempts=$2 attempt interval_status=0 role=child

    if [[ ${pid} == "${ACTIVE_WORKER:-}" ]]; then
        role=worker
    elif [[ ${pid} == "${ACTIVE_MONITOR:-}" ]]; then
        role=monitor
    fi

    WAITED_PROCESS_STATUS=''
    for ((attempt = 0; attempt <= attempts; attempt++)); do
        if ((attempt > 0)); then
            sleep 0.05 || interval_status=$?
        fi
        # shellcheck disable=SC2310 # Predicate failure means the child exited.
        if ! process_is_running "${pid}"; then
            WAITED_PROCESS_STATUS=0
            wait "${pid}" 2>/dev/null || WAITED_PROCESS_STATUS=$?
            # Retire an owned PID at wait, including when a later caller returns an error.
            case ${role} in
                worker) ACTIVE_WORKER='' ;;
                monitor) ACTIVE_MONITOR='' ;;
                *) ;; # Other direct children have no recorded role to retire.
            esac
        fi
        if ((interval_status != 0)); then
            (printf 'TEST ERROR: progress-monitor polling interval failed with status %d (%s wait status %s).\n' \
                "${interval_status}" "${role}" "${WAITED_PROCESS_STATUS:-unobserved}" >&2) || :
            return 2
        fi
        [[ -z ${WAITED_PROCESS_STATUS} ]] || return 0
    done
    return 1
}

wait_for_process_exit() {
    local pid=$1 label=$2 attempts=${3:-300}
    local status=0

    # shellcheck disable=SC2310 # Only an exhausted polling budget starts a timeout phase.
    poll_child_exit "${pid}" "${attempts}" || status=$?
    ((status == 1)) || return "${status}"
    (printf 'FAIL: %s: natural exit was unobserved within the polling limit. Requesting SIGTERM.\n' "${label}") >&2 || :
    kill -TERM -- "${pid}" 2>/dev/null || true
    # shellcheck disable=SC2310
    if poll_child_exit "${pid}" 20; then
        fail "${label}: child wait status after the SIGTERM request was ${WAITED_PROCESS_STATUS}"
    elif (($? == 2)); then
        return 1
    fi
    (printf 'FAIL: %s: exit remained unobserved after SIGTERM. Requesting SIGKILL.\n' "${label}") >&2 || :
    kill -KILL -- "${pid}" 2>/dev/null || true
    # shellcheck disable=SC2310
    if poll_child_exit "${pid}" 20; then
        fail "${label}: child wait status after the SIGKILL request was ${WAITED_PROCESS_STATUS}"
    elif (($? == 2)); then
        return 1
    fi
    fail "${label}: child exit was unobserved after the SIGKILL request"
}

stop_process_bounded() {
    local pid=$1 after_term=0 after_kill=0

    [[ ${pid} =~ ^[1-9][0-9]*$ ]] || return 0
    # shellcheck disable=SC2310 # Reap an already-finished child without signaling it.
    if process_is_running "${pid}"; then
        kill -TERM -- "${pid}" 2>/dev/null || true
    fi
    # shellcheck disable=SC2310 # A clock error and a successful wait can coexist.
    poll_child_exit "${pid}" 20 || after_term=$?
    [[ -z ${WAITED_PROCESS_STATUS} ]] || return "${after_term}"
    kill -KILL -- "${pid}" 2>/dev/null || true
    # shellcheck disable=SC2310
    poll_child_exit "${pid}" 20 || after_kill=$?
    if [[ -z ${WAITED_PROCESS_STATUS} ]]; then
        (printf 'FAIL: process %s could not be collected after SIGKILL\n' "${pid}" >&2) || :
    fi
    if ((after_term == 2)); then
        if ((after_kill != 2)); then
            (printf 'TEST ERROR: child wait status after the polling error and SIGKILL attempt was %s.\n' \
                "${WAITED_PROCESS_STATUS:-unobserved}" >&2) || :
        fi
        return 2
    fi
    return "${after_kill}"
}

stop_active_processes() {
    local cleanup_status=0 observation=0

    if [[ -n ${ACTIVE_WORKER} ]]; then
        # shellcheck disable=SC2310 # A worker failure must not skip the monitor.
        stop_process_bounded "${ACTIVE_WORKER}" || cleanup_status=2
    fi
    if [[ -n ${ACTIVE_MONITOR} ]]; then
        # Let the monitor reap its foreground sleep and observe the stopped worker.
        # shellcheck disable=SC2310 # The child may be reaped even if an interval failed.
        poll_child_exit "${ACTIVE_MONITOR}" 300 || observation=$?
        if ((observation == 2)); then
            cleanup_status=2
        fi
        if [[ -z ${WAITED_PROCESS_STATUS} ]]; then
            if ((observation == 1)); then
                (printf '%s\n' 'TEST ERROR: progress monitor exit was unobserved within the polling limit.' >&2) || :
            fi
            # shellcheck disable=SC2310 # Retain this child's status independently of the first observation.
            stop_process_bounded "${ACTIVE_MONITOR}" || cleanup_status=2
            (printf 'TEST ERROR: progress monitor child status after rescue attempt was %s.\n' \
                "${WAITED_PROCESS_STATUS:-unobserved}" >&2) || :
            cleanup_status=2
        elif ((observation == 0 && WAITED_PROCESS_STATUS != 0)); then
            (printf 'TEST ERROR: progress monitor exited with status %d during cleanup.\n' "${WAITED_PROCESS_STATUS}" >&2) || :
            cleanup_status=2
        fi
    fi
    return "${cleanup_status}"
}

cleanup_progress_test() {
    local primary=$1 cleanup_status=0

    trap - EXIT
    trap '' HUP INT TERM
    # shellcheck disable=SC2310 # Preserve the initial failure and finish fixture cleanup.
    stop_active_processes || cleanup_status=$?
    if [[ -n ${ACTIVE_WORKER} || -n ${ACTIVE_MONITOR} ]]; then
        (printf '%s\n' 'TEST ERROR: retaining the progress-monitor test directory for an unreaped child.' >&2) || :
        cleanup_status=2
    elif ! rm -rf -- "${TEST_ROOT}"; then
        (printf '%s\n' 'TEST ERROR: could not remove the progress-monitor test directory.' >&2) || :
        cleanup_status=2
    fi
    if ((primary != 0)); then
        exit "${primary}"
    fi
    exit "${cleanup_status}"
}

wait_for_text() {
    local file=$1
    local text=$2
    local label=$3
    local attempts=${4:-300}
    local attempt
    local diagnostic=''

    for ((attempt = 0; attempt < attempts; attempt++)); do
        if [[ -r ${file} ]] && grep -Fq -- "${text}" "${file}"; then
            return 0
        fi
        sleep 0.05
    done
    diagnostic=$(tail -n 50 -- "${file}" 2>/dev/null || true)
    fail "${label}: timed out waiting for '${text}' in ${file}"$'\n'"${diagnostic}"
}

wait_for_numeric_occurrences() {
    local file=$1
    local value=$2
    local expected=$3
    local label=$4
    local attempt
    local count=0

    for ((attempt = 0; attempt < 300; attempt++)); do
        count_progress_lines count -Fxc "${value}" "${file}"
        if ((count >= expected)); then
            return 0
        fi
        sleep 0.05
    done
    fail "${label}: expected ${expected} occurrences of ${value}; found ${count}"
}

wait_for_line_count_at_least() {
    local file=$1
    local expected=$2
    local label=$3
    local attempt
    local count=0

    for ((attempt = 0; attempt < 300; attempt++)); do
        if [[ -r ${file} ]]; then
            count=$(wc -l <"${file}") || count=0
        else
            count=0
        fi

        [[ ${count} =~ ^[0-9]+$ ]] || count=0
        if ((count >= expected)); then
            return 0
        fi

        sleep 0.05
    done

    fail "${label}: expected at least ${expected} lines; found ${count}"
}

# Read a live snapshot once. Only the terminal observer can certify completion.
read_gauge_statistic() {
    (($# == 2)) || test_error 'Expected a gauge statistic and a capture.'
    local result
    result=$(LC_ALL=C awk -v metric="$1" '
        BEGIN { maximum = -1 }
        /^#/ { next }
        !/^0*(100|[1-9][0-9]?|0)$/ { invalid = 1; exit }
        {
            sub(/^0+/, "")
            value = $0 + 0
            if (value > maximum) maximum = value
            if (!(value in seen)) {
                seen[value] = 1
                distinct++
            }
        }
        END {
            if (invalid) print "invalid"
            else if (metric == "distinct") printf "%d\n", distinct
            else if (metric != "maximum") exit 2
            else if (maximum < 0) print "empty"
            else printf "%d\n", maximum
        }
    ' <"$2") || test_error 'Cannot read the progress gauge.'
    case ${result} in
        invalid) fail 'Invalid live progress percentage.' ;;
        empty) fail 'No live progress percentage.' ;;
        *)
            [[ ${result} =~ ^(0|[1-9][0-9]?|100)$ || ($1 == distinct && ${result} == 101) ]] \
                || test_error 'Invalid progress statistic.'
            printf '%s\n' "${result}"
            ;;
    esac
}

wait_for_distinct_numeric_values() {
    local file=$1
    local expected=$2
    local label=$3
    local attempt
    local count=0

    for ((attempt = 0; attempt < 300; attempt++)); do
        # shellcheck disable=SC2310 # Propagate the explicit gauge verdict even when the caller inspects it.
        count=$(read_gauge_statistic distinct "${file}") || return "$?"
        if ((count >= expected)); then
            return 0
        fi
        sleep 0.05
    done

    fail "${label}: expected ${expected} distinct numeric values; found ${count}"
}

start_scenario() {
    local name=$1
    local profile=$2
    local monitor=${3:-${FAST_MONITOR}}

    SCENARIO_DIR="${TEST_ROOT}/${name}"
    LOG_FILE="${SCENARIO_DIR}/download.log"
    RESULT_FILE="${SCENARIO_DIR}/result.txt"
    CAPTURE_FILE="${SCENARIO_DIR}/progress.txt"
    mkdir -p -- "${SCENARIO_DIR}"
    : >"${LOG_FILE}"
    : >"${CAPTURE_FILE}"

    sleep 300 &
    ACTIVE_WORKER=$!
    bash "${monitor}" \
        "${LOG_FILE}" "${ACTIVE_WORKER}" "${RESULT_FILE}" "${profile}" \
        "${SCENARIO_DIR}" >>"${CAPTURE_FILE}" &
    ACTIVE_MONITOR=$!
    wait_for_text "${CAPTURE_FILE}" 'Analyzing the webpage...' \
        "${name} monitor startup"
}

# FD 3 reads the original monitor capture after its writer has exited.
assert_terminal_progress() {
    python3 -I -B - "$@" <<'PY_TERMINAL_PROGRESS'
import os
import stat
import sys

previous = -1
complete = False
offset = 0

def refuse(status, message):
    diagnostic = ('FAIL: ' if status == 1 else 'TEST ERROR: ') + message + '\n'
    try:
        os.write(2, diagnostic.encode('ascii'))
    except OSError:
        pass
    raise SystemExit(status)

if (len(sys.argv) != 4 or sys.argv[1] not in ('successful', 'incomplete')
        or not all(value.isascii() and value.isdecimal() and len(value) <= 20 for value in sys.argv[2:])):
    refuse(2, 'Invalid terminal progress observation arguments.')
outcome, lower, upper = sys.argv[1:]
lower, upper = int(lower), int(upper)

try:
    with os.fdopen(3, 'rb') as capture:
        info = os.fstat(capture.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 <= lower <= upper <= info.st_size:
            refuse(2, 'Invalid progress capture or publication bounds.')
        for record in capture:
            start = offset
            offset += len(record)
            if not record.endswith(b'\n'):
                refuse(1, 'Incomplete terminal progress record.')
            line = record[:-1]
            if line.startswith(b'#'):
                positive = line[1:].strip(b' \t') == b'Download complete.'
            else:
                digits = line.lstrip(b'0') or b'0'
                if not line.isdigit() or len(digits) > 3 or int(digits) > 100:
                    refuse(1, 'Invalid global progress percentage.')
                value = int(digits)
                if value < previous:
                    refuse(1, 'Terminal progress decreased.')
                previous = value
                positive = value == 100
                complete |= line == b'100'
            if positive:
                if outcome == 'incomplete':
                    refuse(1, 'Incomplete download reported completion.')
                if offset <= lower:
                    refuse(1, 'Monitor reported completion before result publication.')
                if start < upper:
                    refuse(2, 'Cannot order completion relative to result publication.')
        if offset != info.st_size or os.fstat(capture.fileno()).st_size != offset:
            refuse(2, 'Terminal progress capture changed during observation.')
except OSError:
    refuse(2, 'Unable to inspect terminal progress capture.')
if previous < 0 or (outcome == 'successful' and not complete):
    refuse(1, 'Missing expected terminal progress percentage.')
PY_TERMINAL_PROGRESS
}

finish_progress() {
    local outcome=$1 requested_path=${2:-} capture_fd lower=0 upper=0 final_path
    local field value rest flags='' access_mode

    exec {capture_fd}<"${CAPTURE_FILE}" || test_error 'Cannot open the monitor capture.'
    [[ -f /dev/fd/${capture_fd} && /proc/${ACTIVE_MONITOR}/fd/1 -ef /dev/fd/${capture_fd} ]] \
        || test_error 'Cannot bind the live monitor to its regular capture.'
    while read -r field value rest; do
        if [[ ${field} == flags: && -z ${rest} ]]; then
            flags=${value}
            break
        fi
    done <"/proc/${ACTIVE_MONITOR}/fdinfo/1" || test_error 'Cannot inspect monitor output flags.'
    [[ ${flags} =~ ^[0-7]{1,11}$ ]] || test_error 'Cannot read monitor output flags.'
    flags=$((8#${flags}))
    # Linux fdinfo exposes octal O_APPEND and the low two access-mode bits.
    access_mode=$((flags & 3))
    if ((! (flags & 02000) || (access_mode != 1 && access_mode != 2))); then
        test_error 'Monitor output is not a writable append-only capture.'
    fi
    if [[ ${outcome} == successful ]]; then
        final_path="${SCENARIO_DIR}/${requested_path##*/}"
        [[ ! -e ${RESULT_FILE} && ! -L ${RESULT_FILE} ]] || test_error 'Result exists before fixture publication.'
        : >"${final_path}" || test_error 'Cannot create the fixture output.'
        # The worker remains live through both observations. A record that
        # overlaps this interval cannot establish which side produced it.
        lower=$(stat -Lc %s -- "/dev/fd/${capture_fd}") || test_error 'Cannot observe capture before publication.'
        printf '%s\n' "${final_path}" >"${RESULT_FILE}" || test_error 'Cannot publish the fixture result.'
        upper=$(stat -Lc %s -- "/dev/fd/${capture_fd}") || test_error 'Cannot observe capture after publication.'
    fi
    # shellcheck disable=SC2310 # Preserve each explicit observation status before the capture is released.
    stop_process_bounded "${ACTIVE_WORKER}" || exit "$?"
    # shellcheck disable=SC2310
    wait_for_process_exit "${ACTIVE_MONITOR}" "${outcome} monitor exit" || exit "$?"
    assert_equals '0' "${WAITED_PROCESS_STATUS}" "${outcome} monitor exit status"
    [[ ${CAPTURE_FILE} -ef /dev/fd/${capture_fd} ]] || test_error 'Monitor capture name changed before observation.'
    # shellcheck disable=SC2310 # The Python observer returns the terminal verdict.
    assert_terminal_progress "${outcome}" "${lower}" "${upper}" 3<&"${capture_fd}" || exit "$?"
    exec {capture_fd}<&- || test_error 'Cannot close the progress capture.'
}

finish_success() {
    finish_progress successful "$1"
}

finish_failure() {
    finish_progress incomplete
}

test_terminal_progress_observation() {
    local capture="${TEST_ROOT}/terminal-progress-observation"

    printf '0\n100\n' >"${capture}"
    assert_status_split 0 'completion after the upper bound' \
        assert_terminal_progress successful 2 2 3<"${capture}"
    assert_status_split 2 'completion spanning publication has unknown order' \
        assert_terminal_progress successful 2 3 3<"${capture}"
    assert_equals 'TEST ERROR: Cannot order completion relative to result publication.' "${ASSERT_STDERR}" \
        'publication overlap is reported as an observation error'
    printf '100\n' >>"${capture}"
    assert_status_split 1 'a later 100 does not erase early completion' \
        assert_terminal_progress successful 6 6 3<"${capture}"
    assert_equals 'FAIL: Monitor reported completion before result publication.' "${ASSERT_STDERR}" \
        'complete early line retains its failure'
    printf '0\n# Download complete.\n99\n' >"${capture}"
    assert_status_split 1 'failed download emitted a success message' \
        assert_terminal_progress incomplete 0 0 3<"${capture}"
    assert_equals 'FAIL: Incomplete download reported completion.' "${ASSERT_STDERR}" 'positive message was detected'
    printf '0\n0100\n' >"${capture}"
    assert_status_split 1 'failed download emitted an alternate spelling of 100' \
        assert_terminal_progress incomplete 0 0 3<"${capture}"
    assert_equals 'FAIL: Incomplete download reported completion.' "${ASSERT_STDERR}" 'decimal completion was detected'
    printf '0\n101\n' >"${capture}"
    assert_status_split 1 'global percentage above the permitted range' \
        assert_terminal_progress incomplete 0 0 3<"${capture}"
    assert_equals 'FAIL: Invalid global progress percentage.' "${ASSERT_STDERR}" 'invalid percentage was detected'
    printf '0\n100' >"${capture}"
    assert_status_split 1 'partial completion is not a terminal record' \
        assert_terminal_progress successful 2 2 3<"${capture}"
    assert_equals 'FAIL: Incomplete terminal progress record.' "${ASSERT_STDERR}" 'missing newline was detected'
    printf '7\n010\n00100\n' >"${capture}"
    assert_percentages_never_decrease "${capture}" 'zero-padded decimal gauge'
    printf '010\n9\n' >"${capture}"
    assert_status_split 1 'decimal decrease from padded ten to nine' \
        assert_percentages_never_decrease "${capture}" 'gauge'
    assert_equals 'FAIL: gauge: progress decreased from 10 to 9 at capture line 2' \
        "${ASSERT_STDERR}" 'decrease uses the decimal values'
    printf '101\n' >"${capture}"
    assert_status_split 1 'out-of-range percentage' \
        assert_percentages_never_decrease "${capture}" 'gauge'
    assert_equals 'FAIL: gauge: invalid percentage at capture line 1' \
        "${ASSERT_STDERR}" 'invalid percentage is rejected before arithmetic'

    printf '# Monitor\n0\n00\n08\n8\n010\n' >"${capture}"
    assert_status_split 0 'padded maximum' max_percentage "${capture}"
    assert_equals 10 "${ASSERT_STDOUT}" 'maximum uses decimal gauge values'
    assert_status_split 0 'padded distinct count' read_gauge_statistic distinct "${capture}"
    assert_equals 3 "${ASSERT_STDOUT}" 'different spellings of a gauge value do not show animation'
    printf '0\n0100\n' >"${capture}"
    assert_status_split 0 'padded completion' max_percentage "${capture}"
    assert_equals 100 "${ASSERT_STDOUT}" 'padded completion cannot pass a lower threshold'
    printf '7\n8\n101\n' >"${capture}"
    assert_status_split 1 'invalid live gauge after a valid reading' max_percentage "${capture}"
    assert_equals '' "${ASSERT_STDOUT}" 'invalid gauge cannot publish a partial maximum'
    assert_equals 'FAIL: Invalid live progress percentage.' "${ASSERT_STDERR}" 'invalid maximum was detected'
    assert_status_split 1 'invalid live gauge after two distinct values' \
        wait_for_distinct_numeric_values "${capture}" 2 'animation'
    assert_equals 'FAIL: Invalid live progress percentage.' "${ASSERT_STDERR}" 'invalid gauge stops polling'
    printf '# No reading yet\n' >"${capture}"
    assert_status_split 1 'empty live gauge' max_percentage "${capture}"
    assert_equals '' "${ASSERT_STDOUT}" 'no maximum without a numeric reading'
    assert_equals 'FAIL: No live progress percentage.' "${ASSERT_STDERR}" 'missing gauge was detected'
    assert_status_split 2 'unreadable live gauge' max_percentage "${capture}.missing"
    assert_text_contains "${ASSERT_STDERR}" 'TEST ERROR: Cannot read the progress gauge.' \
        'a read error is distinct from an empty gauge'
}

max_percentage() {
    read_gauge_statistic maximum "$@"
}

assert_percentages_never_decrease() {
    local file=$1
    local label=$2
    local previous=-1
    local current=''
    local line_number=0
    local numeric_count=0

    while IFS= read -r current || [[ -n ${current} ]]; do
        line_number=$((line_number + 1))
        [[ ${current} =~ ^[0-9]+$ ]] || continue
        # The gauge protocol admits zero-padded decimal values in 0..100.
        [[ ${current} =~ ^0*(100|[1-9][0-9]?|0)$ ]] \
            || fail "${label}: invalid percentage at capture line ${line_number}"
        current=${BASH_REMATCH[1]}
        numeric_count=$((numeric_count + 1))

        if ((previous >= 0 && current < previous)); then
            fail "${label}: progress decreased from ${previous} to ${current} at capture line ${line_number}"
        fi
        previous=${current}
    done <"${file}"

    if ((numeric_count == 0)); then
        fail "${label}: no numeric progress values were captured"
    fi
}

test_progress_count_read_failure() {
    local capture="${TEST_ROOT}/numeric-count-probe"
    local receipt="${TEST_ROOT}/numeric-count-reader-receipt"
    local probe="${TEST_ROOT}/numeric-count-probe.sh"

    local constant_receipt="${TEST_ROOT}/constant-reader-receipt"
    local constant_probe="${TEST_ROOT}/constant-reader.sh"
    declare -f read_monitor_integer_constant fail >"${constant_probe}"
    cat >>"${constant_probe}" <<'EOF_CONSTANT_READER'
set -euo pipefail
MONITOR=$1
receipt=$2
sed() {
    [[ $# == 3 && $1 == -n && $2 == *'readonly DOWNLOAD_START='* && $3 == "${MONITOR}" ]] || return 99
    printf '%s\n' reached >"${receipt}" || return "$?"
    printf '%s\n' 5 || return "$?"
    return 37
}
# Startup captures the reader in a substitution. Exercise its explicit status
# handling and allow the parent to observe any forwarded partial output.
read_monitor_integer_constant DOWNLOAD_START || exit "$?"
EOF_CONSTANT_READER
    assert_status_split 37 'constant reader preserves the original read error' \
        bash "${constant_probe}" "${MONITOR}" "${constant_receipt}"
    assert_file_has_line "${constant_receipt}" reached 'constant reader reached its late read failure'
    assert_equals '' "${ASSERT_STDOUT}" 'constant reader discards an incomplete observation'

    : >"${capture}"
    declare -f count_progress_lines wait_for_numeric_occurrences test_error fail >"${probe}"
    cat >>"${probe}" <<'EOF_COUNT_READER'
set -euo pipefail
capture=$1
receipt=$2
grep() {
    [[ $# == 4 && $1 == -Fxc && $2 == -- && $3 == 98 && $4 == "${capture}" ]] || return 99
    printf '%s\n' observed >"${receipt}"
    printf '%s\n' 3
    return 2
}
wait_for_numeric_occurrences "${capture}" 98 3 'failed numeric read'
EOF_COUNT_READER
    assert_status_split 2 'an incomplete count cannot satisfy the plateau' \
        bash "${probe}" "${capture}" "${receipt}"
    assert_file_has_line "${receipt}" observed 'the failing count reader was called'
    assert_text_contains "${ASSERT_STDERR}" 'grep failed with status 2' \
        'the observer preserves the reason for the count failure'
}

# FD 3 holds both ends just for startup, and FD 4 is this test's reader.
# The caller scopes both redirections to this function. Returning closes the
# last reader while the real monitor is writing to the full pipe.
close_progress_reader_during_write() {
    local fifo=$1 log=$2 worker=$3 result=$4 scenario=$5
    local ready='' call='' descriptor='' size='' attempt
    {
        printf 'ready\n' || exit 70
        exec bash "${MONITOR}" "${log}" "${worker}" "${result}" video "${scenario}"
    } >"${fifo}" 3>&- 4<&- &
    ACTIVE_MONITOR=$!
    LC_ALL=C IFS= read -r -n 6 -t 5 -u 4 ready && builtin test "${ready}" = ready || return 74
    exec 3>&- || return 74
    # Read the public pair as bounded bytes, then fill the same FIFO through a
    # separate nonblocking description. The monitor keeps its blocking stdout.
    # FD 4 stays open without further reads until this function returns.
    python3 -IB - "${fifo}" <<'PY_FILL_PROGRESS_FIFO' || return "$?"
import fcntl
import os
import select
import sys
import time

try:
    deadline = time.monotonic() + 5.0
    data = b''
    while data.count(b'\n') < 2:
        if len(data) == 128:
            raise SystemExit(65)
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([4], [], [], remaining)[0]:
            raise SystemExit(75)
        chunk = os.read(4, 128 - len(data))
        if not chunk:
            raise SystemExit(65)
        data += chunk
    percent, label, _ = data.split(b'\n', 2)
    if not (1 <= len(percent) <= 3 and percent.isdigit() and int(percent) <= 100
            and label == b'# Analyzing the webpage...'):
        raise SystemExit(65)

    flags = os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(sys.argv[1], flags), 'wb', buffering=0) as fill:
        if not os.path.samestat(os.fstat(4), os.fstat(fill.fileno())):
            raise OSError
        budget = fcntl.fcntl(fill, fcntl.F_GETPIPE_SZ)
        for block in (bytes(min(4096, budget)), b'x'):
            while True:
                try:
                    written = os.write(fill.fileno(), block)
                except BlockingIOError:
                    break
                if written <= 0 or written > budget:
                    raise OSError
                budget -= written
except OSError:
    raise SystemExit(74) from None
PY_FILL_PROGRESS_FIFO
    # Fedora x86_64 write(2) is syscall 1. Its first operand is the descriptor
    # and its third is the byte count. Only the test's own, unreaped child is
    # eligible. Neither process memory nor syscall arguments are reported.
    for ((attempt = 0; attempt <= 300; attempt++)); do
        if ((attempt > 0)); then
            sleep 0.01 || return 74
        fi
        # shellcheck disable=SC2310 # This predicate distinguishes a departed child from a failed read.
        process_is_running "${ACTIVE_MONITOR}" || return 66
        if ! { IFS=' ' read -r call descriptor _ size _ <"/proc/${ACTIVE_MONITOR}/syscall"; } 2>/dev/null; then
            # shellcheck disable=SC2310 # Recheck the same unreaped child after a procfs read failure.
            process_is_running "${ACTIVE_MONITOR}" || return 66
            return 74
        fi
        if [[ ${call} == 1 && ${descriptor} =~ ^0x[0-9a-f]{1,8}$ &&
            ${size} =~ ^0x[0-9a-f]*[1-9a-f][0-9a-f]*$ &&
            /proc/${ACTIVE_MONITOR}/fd/$((descriptor)) -ef /dev/fd/4 ]]; then
            return 0
        fi
    done
    return 75
}

test_monitor_reader_lifecycle() {
    local partial_capture_lines pipe_log pipe_result pipe_scenario_dir
    local pipe_status pipe_worker reader_value_count
    local probe="${TEST_ROOT}/drain-reader.sh" capture="${TEST_ROOT}/drain-capture"
    local scenario maximum expected

    # Final output attests that the monitor observed the worker's exit during cleanup.
    start_scenario early-cleanup audio
    stop_active_processes
    assert_file_has_line "${CAPTURE_FILE}" '# Download ended before the final file was confirmed.' \
        'early cleanup lets the monitor finish observing its worker'

    # Close the only reader with a nonempty write in flight, then inspect the
    # monitor's own wait status while the download worker is still running.
    pipe_scenario_dir=$(mktemp -d --tmpdir="${TEST_ROOT}" 'closed-progress-pipe.XXXXXXXX') || return
    pipe_log="${pipe_scenario_dir}/download.log"
    pipe_result="${pipe_scenario_dir}/result.txt"
    : >"${pipe_log}"
    mkfifo -- "${pipe_scenario_dir}/progress"
    sleep 300 &
    ACTIVE_WORKER=$!
    pipe_worker=${ACTIVE_WORKER}
    pipe_status=0
    # FD 3 and FD 4 deliberately open the same FIFO for the startup handshake.
    # shellcheck disable=SC2094,SC2310 # The probe returns distinct protocol and observation failures.
    close_progress_reader_during_write "${pipe_scenario_dir}/progress" "${pipe_log}" "${pipe_worker}" \
        "${pipe_result}" "${pipe_scenario_dir}" 3<>"${pipe_scenario_dir}/progress" 4<"${pipe_scenario_dir}/progress" \
        || pipe_status=$?
    if ((pipe_status != 0)); then
        local observed_exit=unobserved
        if [[ -n ${ACTIVE_MONITOR} ]]; then
            # shellcheck disable=SC2310 # No wait intervals or rescue before the first verdict.
            poll_child_exit "${ACTIVE_MONITOR}" 0 && observed_exit=${WAITED_PROCESS_STATUS}
        fi
        case ${pipe_status} in
            65) fail "closed progress reader received an incomplete or invalid first update (monitor ${observed_exit})" ;;
            66) fail "monitor exited before a pending write to the progress reader (monitor ${observed_exit})" ;;
            75) test_error "could not observe the closed-pipe precondition within its bound (monitor ${observed_exit})" ;;
            *) test_error "could not inspect the closed progress pipe (probe ${pipe_status}, monitor ${observed_exit})" ;;
        esac
    fi
    wait_for_process_exit "${ACTIVE_MONITOR}" 'monitor with closed progress reader'
    assert_equals 0 "${WAITED_PROCESS_STATUS}" 'closed progress pipe exits normally'

    # The monitor may exit cleanly even if its test worker has already stopped.
    # Check the owner's running jobs before sending any cleanup signal.
    local running_jobs='' worker_exit=unobserved
    running_jobs=$(builtin jobs -pr) \
        || test_error 'could not observe the worker after the progress reader closed'
    if [[ $'\n'${running_jobs}$'\n' != *$'\n'"${pipe_worker}"$'\n'* ]]; then
        # shellcheck disable=SC2310 # A zero-interval probe can collect an already terminated worker.
        poll_child_exit "${pipe_worker}" 0 && worker_exit=${WAITED_PROCESS_STATUS}
        test_error "closed progress reader lost its worker fixture (worker ${worker_exit})"
    fi
    stop_process_bounded "${pipe_worker}"

    # A partial record must be retained until its terminating newline arrives.
    start_scenario partial-progress-record audio
    printf '%s' 'YTDLP_PROGRESS_V2|media|251|downloa' >>"${LOG_FILE}"

    partial_capture_lines=$(wc -l <"${CAPTURE_FILE}")
    wait_for_line_count_at_least \
        "${CAPTURE_FILE}" "$((partial_capture_lines + 2))" \
        'partial record remains buffered across a monitor cycle'

    assert_file_not_contains \
        "${CAPTURE_FILE}" 'Downloading the audio track - 25%' \
        'unterminated partial record is not processed'

    printf '%s\n' 'ding|250|1000|0|0|0|25.0%|500KiB/s|00:06' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading the audio track - 25%' \
        'partial progress record is reconstructed'
    finish_success '/tmp/partial-record.webm'

    # An oversized logical record may end in the same 64 KiB read as a valid
    # machine record. Discard only the oversized record; never the valid record
    # that follows its newline.
    start_scenario oversized-record-recovery audio
    {
        head -c 1048577 /dev/zero | tr '\0' 'X'
        printf '\n%s\n' \
            'YTDLP_PROGRESS_V2|media|251|downloading|250|1000|0|0|0|25.0%|500KiB/s|00:06'
    } >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading the audio track - 25%' \
        'valid progress after oversized record is preserved'
    finish_success '/tmp/oversized-record-recovery.webm'

    # Render once after the drain. A repeated event must replace the warning
    # whether the record ends in the block crossing the limit or in the next.
    local event='YTDLP_PROGRESS_V2|media|251|downloading|250|1000|0|0|0|25.0%|500KiB/s|00:06'
    local oversized_log="${TEST_ROOT}/oversized.log"
    sed '$d' "${MONITOR}" >"${probe}"
    cat >>"${probe}" <<'EOF_OVERSIZED'
process_is_running() { return 1; }
main "$@" >"$5/drain-capture"
EOF_OVERSIZED
    for scenario in same-block next-block; do
        {
            if [[ ${scenario} == next-block ]]; then
                # Start the oversized record one byte before a 64 KiB boundary.
                printf '%*s\n' "$((65536 - 3 - ${#event}))" ''
            fi
            printf '%s\n' "${event}"
            head -c 1048577 /dev/zero | tr '\0' 'X'
            printf '\n%s\n' "${event}"
        } >"${oversized_log}"
        assert_status_split 0 "oversized event ${scenario}" \
            timeout 5s bash "${probe}" "${oversized_log}" 1 "${TEST_ROOT}/absent" audio "${TEST_ROOT}"
        assert_equals '' "${ASSERT_STDERR}" "oversized event diagnostic ${scenario}"
        assert_terminal_progress incomplete 0 0 3<"${capture}"
        assert_file_contains "${capture}" 'Downloading the audio track - 25%' \
            "repeated event after oversized record ${scenario}"
    done

    # A legacy plan falls back to the next incomplete slot for an unknown
    # ID. Restoring a repeated message must not finish the second slot.
    event='YTDLP_PROGRESS_V2|m|x|finished|0|0|0|0|0|100%||'
    expected=$(map_download_to_zenity "${VIDEO_FALLBACK_WEIGHT_VALUE}")
    for scenario in oversized diagnostic '[#abnote]' 'ARIA2_PLAN|0' 'YTDLP_PLAN_V2|2|a' \
        'YTDLP_POSTPROCESS|started|MetadataParser'; do
        {
            printf '%s\n' 'YTDLP_PLAN|m|v+a|v|a' "${event}"
            if [[ ${scenario} == oversized ]]; then
                head -c 1048577 /dev/zero | tr '\0' 'X'
                printf 'diagnostic\n'
            else
                printf '%s\n' "${scenario}"
            fi
            printf '%s\n' "${event}"
        } >"${oversized_log}"
        assert_status_split 0 "repeated completion ${scenario}" \
            timeout 5s bash "${probe}" "${oversized_log}" 1 "${TEST_ROOT}/absent" video "${TEST_ROOT}"
        assert_equals '' "${ASSERT_STDERR}" "repeated completion diagnostic ${scenario}"
        assert_terminal_progress incomplete 0 0 3<"${capture}"
        assert_file_has_line "${capture}" '# Downloading item 1/2 - 100%' \
            "repeated completion retained its slot after ${scenario}"
        maximum=$(max_percentage "${capture}")
        assert_equals "${expected}" "${maximum}" "repeated completion did not advance the other slot after ${scenario}"
    done

    # Removing the log path while the worker is alive must not create a busy loop.
    # The already-open descriptor remains safe, but no new records can arrive.
    start_scenario reader-unavailable video "${MONITOR}"
    wait_for_text "${CAPTURE_FILE}" 'Analyzing the webpage...' \
        'reader opens the progress log before its path is removed'
    rm -f -- "${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" \
        'Progress information is unavailable; the download continues...' \
        'missing progress log diagnostic'
    sleep 1
    count_progress_lines reader_value_count -Ec '^[0-9]+$' "${CAPTURE_FILE}"
    ((reader_value_count <= 8)) \
        || fail "missing progress log produced an unbounded loop: ${reader_value_count} values"
    finish_failure

    # The open descriptor survives a temporary rename. Require the first
    # advanced percentage to recover the remux caption after repeated warnings.
    start_scenario reader-restored video
    printf '%s\n' 'FFMPEG_PROGRESS_DURATION|1000' 'out_time_us=250' >>"${LOG_FILE}"
    wait_for_numeric_occurrences "${CAPTURE_FILE}" 93 1 'initial remux time'
    mv -- "${LOG_FILE}" "${LOG_FILE}.held"
    wait_for_text "${CAPTURE_FILE}" 'Progress information is unavailable' 'missing log during remux'
    count_progress_lines reader_value_count -Fxc 93 "${CAPTURE_FILE}"
    wait_for_numeric_occurrences "${CAPTURE_FILE}" 93 "$((reader_value_count + 1))" 'second missing log poll'
    mv -- "${LOG_FILE}.held" "${LOG_FILE}"
    printf '%s\n' 'out_time_us=900' >>"${LOG_FILE}"
    wait_for_numeric_occurrences "${CAPTURE_FILE}" 97 1 'remux time after log recovery'
    finish_failure
    local recovered_message
    recovered_message=$(sed -n '/^97$/{n;p;q;}' "${CAPTURE_FILE}") || test_error 'Cannot read the resumed progress caption.'
    assert_equals '# Remuxing the media into an MKV container...' "${recovered_message}" \
        'the first new remux time clears the missing log warning'

    # Records appended immediately before worker exit must be drained from the
    # regular log file before the monitor performs final result verification.
    start_scenario final-log-drain video
    printf '%s\n' \
        'YTDLP_PLAN|media|22|22|' \
        'YTDLP_PROGRESS_V2|media|22|downloading|750|1000|0|0|0|75.0%|2MiB/s|00:01' \
        >>"${LOG_FILE}"
    finish_success '/tmp/final-log-drain.mkv'
    assert_file_contains "${CAPTURE_FILE}" 'Downloading the media - 75%' \
        'final log bytes are drained after worker exit'

    # The prefix alone is a valid postprocessor event. Only a genuine EOF
    # may commit it. Append the suffix after the first read to isolate the
    # final drain from the active reader without relying on a sleep.
    sed '$d' "${MONITOR}" >"${probe}"
    cat >>"${probe}" <<'EOF_FINAL_DRAIN'
scenario=$1
diagnostic=${3:-none}
prefix='YTDLP_POSTPROCESS|started|FFmpeg'
stage=prefix
exec 4>&1
process_is_running() {
    # A confirmed presence separates two failed probes before exit.
    if [[ ${stage} == empty ]]; then
        printf '%sMetadata\n%s' "${prefix}" "${prefix}" >>"${LOG_FILE}" || exit 80
        stage=prefix
        return 2
    elif [[ ${stage} == prefix ]]; then
        [[ ${pending_data} == "${prefix}" ]] || exit 81
        printf '%s' Metadata >>"${LOG_FILE}" || exit 82
        stage=suffix
        if [[ ${scenario} == active || ${scenario%-full} == recover ]]; then return 0; fi
    elif [[ ${scenario} == recover-full && ${stage} == observed ]]; then
        # A full read succeeds and must clear the previous read error.
        printf '%-65536s' $'suffix\n'"${prefix}"$'Metadata\n' >>"${LOG_FILE}" || exit 85
        stage=resumed
        return 2
    elif [[ ${scenario} == recover && ${stage} == observed ]]; then
        printf 'suffix\n%sMetadata\n' "${prefix}" >>"${LOG_FILE}" || exit 85
        stage=resumed
        return 0
    fi
    return 1
}
read() {
    local status=0 route=active
    if [[ ${stage} == suffix && $# == 4 && $2 == -N ]]; then
        stage=observed
        builtin read "$@" || status=$?
        [[ ${status} == 1 && ${chunk} == Metadata ]] || exit 83
        if [[ ${FUNCNAME[*]} == *drain_progress_log* ]]; then route=drain; fi
        if [[ ${scenario} == drain ]]; then chunk=''; fi
        if [[ ${scenario} == active && ${diagnostic} == none ]]; then chunk+=$'\n'"${prefix}"$'Metadata\n'; fi
        if [[ ${scenario} != complete ]]; then status=74; fi
        if [[ ${diagnostic} == write ]]; then
            printf '%s\n' 'fixture read error' >&2 || :
        fi
        printf '%s %s\n' "${route}" "${status}" >&4 || exit 84
        return "${status}"
    fi
    builtin read "$@"
}
if [[ ${scenario} == recover-full ]]; then
    stage=empty
    : >"$2/drain-log"
elif [[ ${scenario} == recover ]]; then
    printf '%sMetadata\n%s' "${prefix}" "${prefix}" >"$2/drain-log"
else
    printf '%s' "${prefix}" >"$2/drain-log"
fi
main "$2/drain-log" 1 "$2/no-result" video "$2" >"$2/drain-capture"
if [[ ${scenario} == complete ]]; then
    # The last byte and its delimiter can arrive in separate reads at exactly 1 MiB.
    saved_message=${message}
    printf -v pending_data '%1048575s' ''
    consume_log_data X
    ((${#pending_data} == 1048576)) || exit 86
    consume_log_data $'\n'
    [[ -z ${pending_data} && ${message} == "${saved_message}" ]] || exit 87
fi
EOF_FINAL_DRAIN
    for scenario in complete drain active recover recover-full; do
        assert_status_split 0 "progress fragment ${scenario}" \
            timeout 5s bash "${probe}" "${scenario}" "${TEST_ROOT}"
        expected="${scenario} 74"
        if [[ ${scenario} == complete ]]; then
            expected='drain 1'
        elif [[ ${scenario%-full} == recover ]]; then
            expected='active 74'
        fi
        assert_equals "${expected}" "${ASSERT_STDOUT}" "progress read witness ${scenario}"
        assert_equals '' "${ASSERT_STDERR}" "progress read diagnostic ${scenario}"
        assert_terminal_progress incomplete 0 0 3<"${capture}"
        assert_file_has_line "${capture}" '# Download ended before the final file was confirmed.' \
            "progress fragment ${scenario} reaches final verification"
        maximum=$(max_percentage "${capture}")
        if [[ ${scenario} == complete ]]; then
            assert_equals 92 "${maximum}" 'complete unterminated record reaches postprocessing'
            assert_file_has_line "${capture}" '# Writing media metadata...' 'final drain joined both fragments'
        elif [[ ${scenario%-full} == recover ]]; then
            assert_file_has_line "${capture}" '# Progress information is unavailable; the download continues...' \
                'interrupted fragment was discarded before recovery'
            count_progress_lines reader_value_count -Fc '# Writing media metadata...' "${capture}"
            assert_equals 2 "${reader_value_count}" 'repeated complete event restored the message after resynchronization'
        else
            ((maximum <= 3)) || fail "failed ${scenario} read advanced beyond analysis"
            assert_file_has_line "${capture}" '# Progress information is unavailable; the download continues...' \
                "failed ${scenario} read reports unavailable progress"
        fi
    done
    # Close only the diagnostic reader. Progress output is still writable.
    python3 -I -B - "${probe}" "${TEST_ROOT}" <<'PY_READ_DIAGNOSTIC'
import os
from pathlib import Path
import subprocess
import sys

probe, directory = sys.argv[1:]
capture = Path(directory) / "drain-capture"
for route in ("active", "drain"):
    command = ["bash", probe, route, directory, "write"]
    control = subprocess.run(command, capture_output=True, timeout=5, check=True)
    assert control.stdout == f"{route} 74\n".encode() and control.stderr == b"fixture read error\n"
    expected = capture.read_bytes()
    assert b"# Progress information is unavailable; the download continues...\n" in expected
    assert expected.endswith(b"# Download ended before the final file was confirmed.\n")
    reader, writer = os.pipe()
    os.close(reader)
    with os.fdopen(writer, "wb") as broken:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=broken, timeout=5, check=True)
    assert result.stdout == control.stdout and capture.read_bytes() == expected, route
PY_READ_DIAGNOSTIC
}

test_monitor_planning_progress() {
    local fallback_video_complete
    local generic_three_expected generic_three_max
    local metadata_capture_lines metadata_download_max metadata_preprocess_max
    local private_after_second_max private_first_max
    local storage_kind

    # Storage diagnostics must not alter the visible phases, speed or ETA.
    for storage_kind in local network; do
        start_scenario "${storage_kind}-storage-presentation" video
        if [[ ${storage_kind} == network ]]; then
            printf '%s\n' \
                'YTDLP_STORAGE|local-disk' \
                'The selected destination requires local disk staging. Media will be copied there after validation.' \
                'Local media workspace: /tmp/private-workspace-fixture' \
                'Allow space for downloaded streams and merged/remuxed output on this local disk.' \
                >>"${LOG_FILE}"
        fi
        metadata_capture_lines=$(wc -l <"${CAPTURE_FILE}")
        wait_for_line_count_at_least "${CAPTURE_FILE}" "$((metadata_capture_lines + 4))" \
            'storage diagnostics cross monitor cycles without changing the phase'
        assert_file_has_line "${CAPTURE_FILE}" '# Analyzing the webpage...' \
            'analysis message stays unchanged'
        metadata_preprocess_max=$(max_percentage "${CAPTURE_FILE}")
        ((metadata_preprocess_max <= 3)) \
            || fail 'storage notice advanced progress before downloading'
        printf '%s\n' \
            'YTDLP_PLAN|media|22|22|' \
            'YTDLP_PROGRESS_V2|media|22|downloading|400|1000|0|0|0|40.0%|21.83MiB/s|00:02' \
            >>"${LOG_FILE}"
        wait_for_text "${CAPTURE_FILE}" \
            'Downloading the media - 40%' 'download after storage diagnostics'
        assert_file_has_line "${CAPTURE_FILE}" \
            '# Downloading the media - 40% - 21.83MiB/s - 00:02 remaining' \
            'percentage, speed and ETA stay intact without a storage suffix'
        printf '%s\n' 'YTDLP_POSTPROCESS|started|MediaPublication' >>"${LOG_FILE}"
        wait_for_text "${CAPTURE_FILE}" \
            'Copying the validated media to the destination...' \
            'final copy phase is visible'
        finish_success "/tmp/${storage_kind}-storage-presentation.mkv"
        assert_file_not_contains "${CAPTURE_FILE}" 'Local disk' \
            'progress excludes the local disk explanation'
        assert_file_not_contains "${CAPTURE_FILE}" 'local disk' \
            'progress excludes staging and space diagnostics'
        assert_file_not_contains "${CAPTURE_FILE}" 'Local media workspace' \
            'progress excludes the workspace diagnostic'
        assert_file_not_contains "${CAPTURE_FILE}" 'YTDLP_STORAGE|' \
            'storage events are not displayed as text'
        if [[ ${storage_kind} == network ]]; then
            assert_file_has_line "${LOG_FILE}" 'YTDLP_STORAGE|local-disk' \
                'the storage event remains in the diagnostic log'
            assert_file_contains "${LOG_FILE}" 'requires local disk staging' \
                'technical storage diagnostics remain in the log'
        fi
    done

    start_scenario local-disk-storage-malformed video
    printf '%s\n' 'YTDLP_STORAGE|local-disk|unexpected' >>"${LOG_FILE}"
    printf '%s\n' 'YTDLP_PLAN|media|22|22|' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Preparing the selected media streams...' \
        'malformed storage event crosses one monitor cycle'
    assert_file_not_contains "${CAPTURE_FILE}" 'Local disk space is used' \
        'malformed storage notice is ignored'
    finish_success '/tmp/local-disk-storage-malformed.mkv'

    fallback_video_complete=$(map_download_to_zenity 80)

    # Regression guard: --parse-metadata creates a MetadataParser postprocessor
    # at yt-dlp's pre_process stage. The generic postprocess progress hook fires
    # before before_dl/YTDLP_PLAN. It must not move the global Zenity bar into
    # the 92..98 final post-processing phase.
    start_scenario metadata-preprocess-before-download video
    printf '%s\n' \
        'YTDLP_POSTPROCESS|started|MetadataParser' \
        'YTDLP_POSTPROCESS|finished|MetadataParser' \
        >>"${LOG_FILE}"

    metadata_capture_lines=$(wc -l <"${CAPTURE_FILE}")
    wait_for_line_count_at_least \
        "${CAPTURE_FILE}" "$((metadata_capture_lines + 2))" \
        'MetadataParser pre-process records cross a monitor cycle'

    metadata_preprocess_max=$(max_percentage "${CAPTURE_FILE}")
    if [[ ! ${metadata_preprocess_max} =~ ^[0-9]+$ ]] \
        || ((metadata_preprocess_max > 3)); then
        fail "MetadataParser pre_process advanced Zenity before download: ${metadata_preprocess_max}"
    fi

    printf '%s\n' \
        'YTDLP_PLAN|media|22|22|' \
        'YTDLP_PROGRESS_V2|media|22|downloading|110|1000|0|0|0|11.0%|10.24MiB/s|00:31' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading the media - 11%' \
        'download progress after MetadataParser pre_process'
    metadata_download_max=$(max_percentage "${CAPTURE_FILE}")
    assert_equals '14' "${metadata_download_max}" \
        '11 percent media progress maps to 14 percent global progress'
    assert_percentages_never_decrease \
        "${CAPTURE_FILE}" 'MetadataParser pre_process regression'
    finish_success '/tmp/metadata-preprocess-before-download.mkv'

    # Regression guard: the private direct PLAN pass knows the transfer count,
    # but that count was not forwarded to the monitor. With two direct items,
    # the first completed aria2 item could therefore look like 100% of all
    # known bytes and jump the global bar to 90% before item 2 appeared.
    start_scenario private-direct-aria-plan video
    {
        printf '%s\n' 'ARIA2_PLAN|2'
        printf '\r[#a1b2c3 10MiB/10MiB(100%%) CN:8 DL:2MiB ETA:0s]\r'
    } >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" '100% (aria2c)' \
        'private direct first aria item'
    private_first_max=$(max_percentage "${CAPTURE_FILE}")
    assert_equals "${fallback_video_complete}" "${private_first_max}" \
        'first private video item uses the two-stream fallback weight'
    printf '\r[#d4e5f6 2MiB/10MiB(20%%) CN:8 DL:1MiB ETA:8s]\r' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/2 - 20% (aria2c)' \
        'private direct second aria item'
    private_after_second_max=$(max_percentage "${CAPTURE_FILE}")
    assert_equals "${fallback_video_complete}" "${private_after_second_max}" \
        'real-byte weighting cannot regress the prior fallback display'
    assert_percentages_never_decrease \
        "${CAPTURE_FILE}" 'private direct aria progress'
    finish_success '/tmp/private-direct-aria-plan.mkv'

    # A combined direct video is one transfer item, not the old video fallback
    # assumption of two streams.
    start_scenario private-direct-combined-video video
    printf '%s\n' 'ARIA2_PLAN|1' >>"${LOG_FILE}"
    printf '\r[#a1b2c3 4MiB/10MiB(40%%) CN:8 DL:1MiB ETA:6s]\r' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading the media - 40% (aria2c)' \
        'combined direct video uses the exact private transfer count'
    finish_success '/tmp/private-direct-combined-video.mkv'

    # More than two planned transfers retain the generic equal-item fallback.
    start_scenario private-direct-three-items video
    {
        printf '%s\n' 'ARIA2_PLAN|3'
        printf '\r[#a1b2c3 10MiB/10MiB(100%%) CN:8 DL:2MiB ETA:0s]\r'
    } >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 1/3 - 100% (aria2c)' \
        'generic three-item direct plan'
    generic_three_expected=$(map_download_to_zenity "$((100 / 3))")
    generic_three_max=$(max_percentage "${CAPTURE_FILE}")
    assert_equals "${generic_three_expected}" "${generic_three_max}" \
        'three-item plan does not receive the video/audio fallback'
    finish_success '/tmp/private-direct-three-items.mkv'
}

test_monitor_direct_transfer_progress() {
    local weighted_max

    # Scenario: direct video transfer handled by aria2c.
    start_scenario direct-aria-video video
    printf '%s\n' 'YTDLP_PLAN|media|18|18|' >>"${LOG_FILE}"
    printf '\r[#a1b2c3 4MiB/10MiB(40%%) CN:8 DL:1MiB ETA:6s]\r' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" '40% (aria2c)' 'direct aria percentage'
    assert_file_has_no_line "${CAPTURE_FILE}" '100' 'aria local percentage is not global completion'
    finish_success '/tmp/direct-video.mkv'

    # Two direct aria2 streams with very different sizes must be aggregated by
    # transferred bytes instead of averaging their local percentages equally.
    start_scenario aria-weighted-video video
    {
        printf '%s\n' 'YTDLP_PLAN|media||137|140'
        printf '\r[#a1b2c3 900.0MiB/1000.0MiB(90%%) CN:8 DL:8MiB ETA:12s]\r'
        printf '\r[#d4e5f6 1.0MiB/10.0MiB(10%%) CN:2 DL:1MiB ETA:9s]\r'
    } >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/2 - 10% (aria2c)' \
        'second aria stream is rendered'
    weighted_max=$(max_percentage "${CAPTURE_FILE}")
    assert_equals '80' "${weighted_max}" 'aria progress is weighted by transferred bytes'
    finish_success '/tmp/aria-weighted-video.mkv'

    # aria2c fallback without a YTDLP_PLAN record. This is the compatibility path
    # used by legacy or incomplete event streams and must still update Zenity.
    start_scenario aria-without-plan-audio audio
    printf '\r[#a1b2c3 4MiB/10MiB(40%%) CN:8 DL:1MiB ETA:6s]\r' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" '40% (aria2c)' 'aria fallback percentage'
    assert_file_has_line "${CAPTURE_FILE}" '39' \
        'aria fallback percentage maps into the global phase'
    finish_success '/tmp/aria-fallback-audio.webm'

    # Scenario: direct native audio transfer.
    start_scenario direct-audio audio
    printf '%s\n' \
        'YTDLP_PLAN|media|251|251|' \
        'YTDLP_PROGRESS_V2|media|251|downloading|250|1000|0|0|0|25.0%|500KiB/s|00:06' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading the audio track - 25%' \
        'native audio percentage'
    printf '%s\n' \
        'YTDLP_PROGRESS_V2|media|251|finished|1000|1000|0|0|0|100.0%|1MiB/s|00:00' \
        >>"${LOG_FILE}"
    finish_success '/tmp/audio.webm'
}

test_monitor_native_transfer_progress() {
    local bootstrap_max

    # Scenario: one file downloaded directly by yt-dlp.
    start_scenario native-single video
    printf '%s\n' \
        'YTDLP_PLAN|media|22|22|' \
        'YTDLP_PROGRESS_V2|media|22|downloading|600|1000|0|0|0|60.0%|2MiB/s|00:03' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading the media - 60%' \
        'native direct percentage'
    finish_success '/tmp/native.mp4'

    # Scenario: fragmented HLS without a reliable byte total.
    start_scenario hls-fragments video
    printf '%s\n' \
        'YTDLP_PLAN|media|hls-720|hls-720|' \
        'YTDLP_PROGRESS_V2|media|hls-720|downloading|0|0|0|3|10||1MiB/s|00:07' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading the media - 30%' \
        'HLS fragment percentage'
    finish_success '/tmp/hls.mkv'

    # yt-dlp may report a tiny HLS manifest/bootstrap record as 100% at fragment
    # 0/N. It must remain at the beginning of the global transfer phase.
    start_scenario hls-bootstrap-record video
    printf '%s\n' \
        'YTDLP_PLAN|media|96-21|96-21|' \
        'YTDLP_PROGRESS_V2|media|96-21|downloading|1024|0|1024.0|0|473|100.0%|2KiB/s|Unknown' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading the media - 0%' \
        'HLS bootstrap record is ignored'
    bootstrap_max=$(max_percentage "${CAPTURE_FILE}")
    [[ ${bootstrap_max} =~ ^[0-9]+$ ]] || fail 'HLS bootstrap capture has no numeric progress'
    ((bootstrap_max <= 5)) || fail 'HLS fragment 0/N must not advance the transfer phase'
    printf '%s\n' \
        'YTDLP_PROGRESS_V2|media|96-21|downloading|23528240|0|1000442128|10|473|2.4%|24MiB/s|00:30' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading the media - 2%' \
        'HLS media fragments advance normally after bootstrap'
    printf '%s\n' \
        'YTDLP_PROGRESS_V2|media|96-21|downloading|23528240|0|2000000000.5|11|473|1.2%||' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading the media - 1%' 'revised estimate updates the item'
    assert_percentages_never_decrease "${CAPTURE_FILE}" 'revised estimate preserves the overall gauge'
    finish_success '/tmp/hls-bootstrap.mkv'

    # An unknown-size transfer may animate within a narrow range, but every
    # percentage sent to Zenity must remain greater than or equal to the previous
    # one. The former triangular pulse regressed within a few ticks.
    start_scenario unknown-size-monotonic video
    printf '%s\n' \
        'YTDLP_PLAN|media|unknown-size|unknown-size|' \
        'YTDLP_PROGRESS_V2|media|unknown-size|downloading|0|0|0|0|0|||Unknown' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading the media - size unknown' \
        'unknown-size monotonic phase'
    wait_for_numeric_occurrences "${CAPTURE_FILE}" 7 1 \
        'unknown-size progress reaches its bounded plateau'
    finish_success '/tmp/unknown-size.mkv'

    # A long remux must move only forward through the post-processing envelope.
    # Waiting here makes the regression deterministic: the former bounded pulse
    # reached its upper bound and then emitted smaller percentages.
    start_scenario postprocess-monotonic video
    printf '%s\n' \
        'YTDLP_PLAN|media|22|22|' \
        'YTDLP_PROGRESS_V2|media|22|finished|1000|1000|0|0|0|100.0%|2MiB/s|00:00' \
        'YTDLP_POSTPROCESS|started|FFmpegVideoRemuxer' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" \
        'Remuxing the media into an MKV container...' \
        'long remux monotonic phase'
    wait_for_numeric_occurrences "${CAPTURE_FILE}" 98 3 \
        'post-processing progress remains at its upper plateau'
    finish_success '/tmp/postprocess-monotonic.mkv'

    # Scenario: fragmented DASH with an estimated size.
    start_scenario dash-fragments video
    printf '%s\n' \
        'YTDLP_PLAN|media|dash-1080|dash-1080|' \
        'YTDLP_PROGRESS_V2|media|dash-1080|downloading|400|0|1000|4|10||2MiB/s|00:05' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading the media - 40%' \
        'DASH estimated-byte percentage'
    finish_success '/tmp/dash.mkv'
}

test_monitor_video_audio_weighting() {
    local audio_half_expected audio_half_max
    local download_complete_expected download_complete_max
    local known_audio_half_expected known_audio_half_max
    local known_video_complete_expected known_video_complete_max
    local transition_max video_complete_expected video_partial_expected
    local video_complete_max video_partial_max

    # Compute the display checkpoints from the documented 80/20 fallback.
    # At 99% video progress the internal percentage is floor(99 * 0.8).
    video_partial_expected=$(map_download_to_zenity 79)
    video_complete_expected=$(map_download_to_zenity 80)
    audio_half_expected=$(map_download_to_zenity 90)
    download_complete_expected=$(map_download_to_zenity 100)

    # Regression guard: when neither stream has a reliable total yet, the
    # explicit full-video plan reserves 80% for video and 20% for audio.
    start_scenario native-video-audio-unknown-sizes video
    printf '%s\n' \
        'YTDLP_PLAN|media|137+140|137|140' \
        'YTDLP_PROGRESS_V2|media|137|downloading|0|0|0|0|0|99.0%||Unknown' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 1/2 - 99%' \
        'unknown-size video near completion'
    video_partial_max=$(max_percentage "${CAPTURE_FILE}")
    assert_equals "${video_partial_expected}" "${video_partial_max}" \
        '99% of the unknown-size video occupies 79% of the download phase'
    printf '%s\n' \
        'YTDLP_PROGRESS_V2|media|137|finished|0|0|0|0|0|100.0%||Unknown' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 1/2 - 100%' \
        'unknown-size video completion'
    video_complete_max=$(max_percentage "${CAPTURE_FILE}")
    assert_equals "${video_complete_expected}" "${video_complete_max}" \
        'completed unknown-size video occupies its fallback share'

    printf '%s\n' \
        'YTDLP_PROGRESS_V2|media|140|downloading|0|0|0|0|0|50.0%||Unknown' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/2 - 50%' \
        'unknown-size audio midpoint'
    audio_half_max=$(max_percentage "${CAPTURE_FILE}")
    assert_equals "${audio_half_expected}" "${audio_half_max}" \
        'audio midpoint advances the final half of its fallback share'

    printf '%s\n' \
        'YTDLP_PROGRESS_V2|media|140|finished|0|0|0|0|0|100.0%||Unknown' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/2 - 100%' \
        'unknown-size audio completion'
    download_complete_max=$(max_percentage "${CAPTURE_FILE}")
    assert_equals "${download_complete_expected}" "${download_complete_max}" \
        'both unknown-size streams fill only the download phase'
    assert_file_has_no_line "${CAPTURE_FILE}" '100' \
        'two-stream transfer completion is not final media completion'
    assert_percentages_never_decrease \
        "${CAPTURE_FILE}" 'unknown-size video/audio fallback'
    finish_success '/tmp/native-video-audio-unknown-sizes.mkv'

    # Once both totals are known, byte weighting takes priority over 80/20.
    # A 900-byte video plus 100-byte audio is 90% complete at audio byte zero.
    start_scenario native-video-audio-known-sizes video
    printf '%s\n' \
        'YTDLP_PLAN|media|137+140|137|140' \
        'YTDLP_PROGRESS_V2|media|137|finished|900|900|0|0|0|100.0%||Unknown' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 1/2 - 100%' \
        'known-size video completion before audio total'
    printf '%s\n' \
        'YTDLP_PROGRESS_V2|media|140|downloading|0|100|0|0|0|0.0%||Unknown' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/2 - 0%' \
        'known-size audio start'
    known_video_complete_expected=$(map_download_to_zenity \
        "$((900 * 100 / (900 + 100)))")
    known_video_complete_max=$(max_percentage "${CAPTURE_FILE}")
    assert_equals \
        "${known_video_complete_expected}" "${known_video_complete_max}" \
        'known 900/100 byte totals override the 80/20 fallback'

    printf '%s\n' \
        'YTDLP_PROGRESS_V2|media|140|downloading|50|100|0|0|0|50.0%||Unknown' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/2 - 50%' \
        'known-size audio midpoint'
    known_audio_half_expected=$(map_download_to_zenity \
        "$((950 * 100 / (900 + 100)))")
    known_audio_half_max=$(max_percentage "${CAPTURE_FILE}")
    assert_equals \
        "${known_audio_half_expected}" "${known_audio_half_max}" \
        'known byte weighting tracks audio bytes exactly'

    printf '%s\n' \
        'YTDLP_PROGRESS_V2|media|140|finished|100|100|0|0|0|100.0%||Unknown' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/2 - 100%' \
        'known-size audio completion'
    download_complete_max=$(max_percentage "${CAPTURE_FILE}")
    assert_equals "${download_complete_expected}" "${download_complete_max}" \
        'known-size streams fill the download phase'
    assert_percentages_never_decrease \
        "${CAPTURE_FILE}" 'known-size video/audio weighting'
    finish_success '/tmp/native-video-audio-known-sizes.mkv'

    # If late totals reveal that the real byte ratio is below the earlier 80/20
    # approximation, the stable display holds its prior value instead of moving
    # backward. It resumes once the real transfer catches up.
    start_scenario native-video-audio-weight-transition video
    printf '%s\n' \
        'YTDLP_PLAN|media|137+140|137|140' \
        'YTDLP_PROGRESS_V2|media|137|finished|0|0|0|0|0|100.0%||Unknown' \
        'YTDLP_PROGRESS_V2|media|140|downloading|0|900|0|0|0|0.0%||Unknown' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/2 - 0%' \
        'transition starts from the fallback display'
    printf '%s\n' \
        'YTDLP_PROGRESS_V2|media|137|finished|100|100|0|0|0|100.0%|1MiB/s|Unknown' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" \
        'Downloading item 1/2 - 100% - 1MiB/s' \
        'late video total enables real-byte weighting'
    transition_max=$(max_percentage "${CAPTURE_FILE}")
    assert_equals "${video_complete_expected}" "${transition_max}" \
        'lower real-byte estimate cannot regress the fallback display'
    assert_percentages_never_decrease \
        "${CAPTURE_FILE}" 'fallback-to-byte-weight transition'

    printf '%s\n' \
        'YTDLP_PROGRESS_V2|media|140|finished|900|900|0|0|0|100.0%||Unknown' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/2 - 100%' \
        'transition completes after audio transfer'
    download_complete_max=$(max_percentage "${CAPTURE_FILE}")
    assert_equals "${download_complete_expected}" "${download_complete_max}" \
        'real-byte transition eventually reaches the download boundary'
    finish_success '/tmp/native-video-audio-weight-transition.mkv'
}

test_monitor_composite_and_postprocess_progress() {
    local first_max

    # Separate video and audio streams: the first local 100% must stay below global completion.
    start_scenario composite-video-audio video
    printf '%s\n' 'YTDLP_PLAN|media|137+140|137|140' >>"${LOG_FILE}"
    printf '\r[#aaa111 10MiB/10MiB(100%%) CN:8 DL:2MiB ETA:0s]\r' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 1/2 - 100%' \
        'first composite item completion'
    first_max=$(max_percentage "${CAPTURE_FILE}")
    [[ ${first_max} =~ ^[0-9]+$ ]] || fail 'composite capture has no numeric progress'
    ((first_max < 90)) || fail 'first stream must not fill the global download range'
    printf '\r[#bbb222 1MiB/10MiB(10%%) CN:8 DL:1MiB ETA:9s]\r' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/2 - 10%' \
        'second composite item progress'
    printf '\r[#bbb222 10MiB/10MiB(100%%) CN:8 DL:2MiB ETA:0s]\r' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/2 - 100%' \
        'second composite item completion'
    assert_file_has_no_line "${CAPTURE_FILE}" '100' 'composite downloads do not complete before merge'
    printf '%s\n' 'YTDLP_POSTPROCESS|started|FFmpegMerger' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Merging the video and audio streams...' \
        'MKV merge phase'
    finish_success '/tmp/composite.mkv'

    # Scenario: mixed composite path with native and aria2c-managed streams.
    start_scenario mixed-native-aria video
    printf '%s\n' \
        'YTDLP_PLAN|media|hls-720+140|hls-720|140' \
        'YTDLP_PROGRESS_V2|media|hls-720|finished|1000|1000|0|10|10|100.0%|2MiB/s|00:00' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 1/2 - 100%' \
        'mixed native item completion'
    printf '\r[#d00d42 5MiB/10MiB(50%%) CN:8 DL:1MiB ETA:5s]\r' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/2 - 50% (aria2c)' \
        'mixed aria item association'
    finish_success '/tmp/mixed.mkv'

    # Scenario: authenticated HLS first repairs MPEG-TS-in-MP4, then performs
    # the final stream-copy remux into MKV.
    start_scenario hls-fixup-remux video
    printf '%s\n' \
        'YTDLP_PLAN|media|96-21|96-21|' \
        'YTDLP_PROGRESS_V2|media|96-21|finished|1000|1000|0|0|0|100.0%|2MiB/s|00:00' \
        'YTDLP_POSTPROCESS|started|FixupM3u8' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Repairing the downloaded media...' \
        'HLS MPEG-TS-in-MP4 fixup phase'
    printf '%s\n' 'YTDLP_POSTPROCESS|started|FFmpegVideoRemuxer' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Remuxing the media into an MKV container...' \
        'HLS final MKV remux phase'
    finish_success '/tmp/hls-fixed.mkv'

    # Scenario: remuxing and audio extraction remain indeterminate finalization phases.
    start_scenario remux-mkv video
    printf '%s\n' \
        'YTDLP_PLAN|media|18|18|' \
        'YTDLP_PROGRESS_V2|media|18|finished|1000|1000|0|0|0|100.0%|2MiB/s|00:00' \
        'YTDLP_POSTPROCESS|started|FFmpegVideoRemuxer' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Remuxing the media into an MKV container...' \
        'MKV remux phase'
    assert_file_has_no_line "${CAPTURE_FILE}" '100' 'remux phase stays below 100%'
    finish_success '/tmp/remux.mkv'

    start_scenario extract-audio audio
    printf '%s\n' \
        'YTDLP_PLAN|media|18|18|' \
        'YTDLP_POSTPROCESS|started|FFmpegExtractAudio' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Extracting the native audio track...' \
        'audio extraction phase'
    finish_success '/tmp/extracted.opus'

    # Unknown total: the progress bar must move while remaining bounded.
    start_scenario unknown-size video
    printf '%s\n' 'YTDLP_PLAN|media|18|18|' >>"${LOG_FILE}"
    printf '\r[#c0ffee 4MiB/0B CN:8 DL:1MiB]\r' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'size unknown (aria2c)' 'unknown-size fallback'
    wait_for_distinct_numeric_values "${CAPTURE_FILE}" 2 \
        'unknown-size progress remains animated'
    finish_success '/tmp/unknown.mkv'

    # A late download line must not replace an active post-processing phase.
    start_scenario late-progress video
    printf '%s\n' \
        'YTDLP_PLAN|media|18|18|' \
        'YTDLP_POSTPROCESS|started|FFmpegMetadata' \
        'YTDLP_PROGRESS_V2|media|18|downloading|100|1000|0|0|0|10.0%|1MiB/s|00:09' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Writing media metadata...' 'late-progress phase'
    assert_file_not_contains "${CAPTURE_FILE}" 'Downloading the media - 10%' \
        'late download output is ignored after post-processing starts'
    finish_success '/tmp/late.mkv'
}

# A stopped fixture worker makes the production monitor drain the complete
# record before its last render. Compare whole lines, including padding.
test_monitor_byte_estimates() {
    local dir="${TEST_ROOT}/byte-estimates" worker downloaded total estimate expected expected_bar topology key
    local variant caption actual aria_record weighted_cases=0
    local -a mismatches=()
    mkdir -- "${dir}"
    true &
    worker=$!
    wait "${worker}"
    while read -r downloaded total estimate expected; do
        printf 'YTDLP_PROGRESS_V2|m|v|downloading|%s|%s|%s|2|10|15%%||\n' \
            "${downloaded}" "${total}" "${estimate}" >"${dir}/log"
        timeout 4s bash "${MONITOR}" "${dir}/log" "${worker}" "${dir}/absent" audio "${dir}" >"${dir}/out"
        assert_file_has_line "${dir}/out" "# Downloading the audio track - ${expected}%" \
            "estimated bytes: ${downloaded}/${total}/${estimate}"
        expected_bar=$(map_download_to_zenity "${expected}")
        assert_file_has_line "${dir}/out" "${expected_bar}" 'aggregate byte percentage'
        assert_file_has_no_line "${dir}/out" '100' 'byte estimate cannot confirm publication'
    done <<'ESTIMATES'
600 0 1000 60
600 0 1000.0 60
600 0 1000.875 60
600 0 0 20
600 1200 1000.0 50
600 1000.0 1200.0 50
600.0 1000 0 0
600 0 0.9999999999999999 20
600 0 1000.0x 20
600 0 1000,0 20
600 0 1e+25 20
600 0 10000000000000000.0 20
50000000000000 100000000000000 0 50
4500000000000000 0 9000000000000000.0 50
4500000000000000 0 9000000000000000.1 20
4500000000000000 9000000000000000 9000000000000000.1 50
4500000000000000 0 9000000000000001 20
ESTIMATES
    # Check byte aggregation independently of the percentage reported by aria2.
    # A fractional excess saturates, an oversized whole part is rejected.
    while read -r expected aria_record; do
        printf '%s\n' "${aria_record}" >"${dir}/log"
        timeout 4s bash "${MONITOR}" "${dir}/log" "${worker}" "${dir}/absent" audio "${dir}" >"${dir}/out"
        expected_bar=$(map_download_to_zenity "${expected}")
        assert_file_has_line "${dir}/out" "${expected_bar}" "aria2 bytes: ${aria_record}"
    done <<'ARIA_SIZES'
50 [#a 4500000000000000B/8185.453TiB(49%)]
0 [#a 16777217TiB/1TiB(0%)]
50 [#a 1.5MiB/3MiB(50%)]
ARIA_SIZES
    for topology in planned discovered; do
        {
            if [[ ${topology} == planned ]]; then
                printf '%s\n' 'YTDLP_PLAN_V2|2|v|a'
            fi
            for downloaded in 0 4500000000000000; do
                for key in v a; do
                    printf 'YTDLP_PROGRESS_V2|m|%s|downloading|%s|6000000000000000|0|0|0|||\n' "${key}" "${downloaded}"
                done
            done
        } >"${dir}/log"
        timeout 4s bash "${MONITOR}" "${dir}/log" "${worker}" "${dir}/absent" video "${dir}" >"${dir}/out"
        assert_file_has_line "${dir}/out" '68' "75 percent across large ${topology} streams"
        assert_file_has_no_line "${dir}/out" '90' 'partial inputs cannot complete the download phase'
    done
    # A time with no usable duration must not advance the next remux.
    printf '%s\n' 'FFMPEG_PROGRESS_DURATION|0' 'out_time_us=500' \
        'FFMPEG_PROGRESS_DURATION|9000000000000000' 'out_time_us=4500000000000000' >"${dir}/log"
    timeout 4s bash "${MONITOR}" "${dir}/log" "${worker}" "${dir}/absent" video "${dir}" >"${dir}/out"
    assert_file_has_line "${dir}/out" '95' 'exact midpoint of the remux phase'

    # A new time clears the warning. Neither an invalid timestamp nor a
    # MetadataParser hook should replace the last usable remux update.
    {
        printf '%s\n' 'FFMPEG_PROGRESS_DURATION|1000' 'out_time_us=250'
        head -c 1048577 /dev/zero | tr '\0' 'X'
        printf '\n%s\n%s\n' 'out_time_us=invalid' 'YTDLP_POSTPROCESS|finished|MetadataParser'
    } >"${dir}/log"
    timeout 4s bash "${MONITOR}" "${dir}/log" "${worker}" "${dir}/absent" video "${dir}" >"${dir}/out"
    assert_file_contains "${dir}/out" 'oversized record' 'invalid time retained the warning'
    printf '%s\n' 'out_time_us=500' >>"${dir}/log"
    timeout 4s bash "${MONITOR}" "${dir}/log" "${worker}" "${dir}/absent" video "${dir}" >"${dir}/out"
    assert_file_has_line "${dir}/out" '95' 'remux time advanced after the rejected record'
    assert_file_has_line "${dir}/out" '# Remuxing the media into an MKV container...' \
        'remux text recovered with its time'

    # Keep one component at zero. The other can contribute at most its
    # own size, including after size revisions and counterless completion.
    for variant in revised finished percent native-overrun aria-overrun \
        aria-unplanned aria-partial aria-late-plan aria-unplanned-pair aria-next-block; do
        caption='# Downloading item 1/2 - 100%'
        case ${variant} in
            revised | finished | percent)
                expected=70
                printf '%s\n' 'YTDLP_PLAN_V2|2|v|a' \
                    'YTDLP_PROGRESS_V2|m|a|downloading|0|30|0|0|0|||' >"${dir}/log"
                if [[ ${variant} == revised ]]; then
                    printf '%s\n' 'YTDLP_PROGRESS_V2|m|v|downloading|80|0|100|0|0|||' \
                        'YTDLP_PROGRESS_V2|m|v|finished|70|70|0|0|0|||' >>"${dir}/log"
                else
                    printf '%s\n' 'YTDLP_PROGRESS_V2|m|v|downloading|10|70|0|0|0|||' >>"${dir}/log"
                    if [[ ${variant} == finished ]]; then
                        printf '%s\n' 'YTDLP_PROGRESS_V2|m|v|finished|0|0|0|0|0|||' >>"${dir}/log"
                    else
                        expected=10
                        printf '%s\n' 'YTDLP_PROGRESS_V2|m|v|downloading|10|0|0|0|0|100%||' >>"${dir}/log"
                    fi
                fi
                ;;
            native-overrun)
                expected=10
                printf '%s\n' 'YTDLP_PLAN_V2|2|v|a' \
                    'YTDLP_PROGRESS_V2|m|a|downloading|0|90|0|0|0|||' \
                    'YTDLP_PROGRESS_V2|m|v|downloading|100|10|0|0|0|||' >"${dir}/log"
                ;;
            aria-overrun)
                expected=10
                caption='# Downloading item 2/2 - 100% (aria2c)'
                printf '%s\n' 'ARIA2_PLAN|2' '[#a 0B/90B(0%)]' '[#b 100B/10B(100%)]' >"${dir}/log"
                ;;
            aria-unplanned)
                expected=50
                caption+=' (aria2c)'
                printf '%s\n' '[#a 10B/10B(100%)]' >"${dir}/log"
                ;;
            aria-partial)
                # Round down the item average before mapping it to Zenity.
                expected=49
                caption='# Downloading item 1/2 - 99% (aria2c)'
                printf '%s\n' '[#a 99B/100B(99%)]' >"${dir}/log"
                ;;
            aria-late-plan)
                expected=80
                caption+=' (aria2c)'
                printf '%s\n' '[#a 99B/100B(99%)]' 'ARIA2_PLAN|2' '[#a 100B/100B(100%)]' >"${dir}/log"
                ;;
            aria-next-block)
                # A following GID cannot supply a missing percentage for this item.
                expected=0
                caption='# Downloading item 1/2 - size unknown (aria2c) - 1MiB'
                printf '%s\n' '[#a 4MiB/0B CN:8 DL:1MiB] [#b (98%) DL:9B]' >"${dir}/log"
                ;;
            aria-unplanned-pair)
                expected=10
                caption='# Downloading item 2/2 - 100% (aria2c)'
                printf '%s\n' '[#a 0B/90B(0%)]' '[#b 10B/10B(100%)]' >"${dir}/log"
                ;;
            *) test_error 'Unknown byte-weighting variant.' ;;
        esac
        timeout 4s bash "${MONITOR}" "${dir}/log" "${worker}" "${dir}/absent" video "${dir}" >"${dir}/out"
        assert_file_has_line "${dir}/out" "${caption}" "last component update: ${variant}"
        expected_bar=$(map_download_to_zenity "${expected}")
        actual=$(max_percentage "${dir}/out")
        if [[ ${actual} != "${expected_bar}" ]]; then
            mismatches+=("${variant}=${actual}/${expected_bar}")
        fi
        ((weighted_cases += 1))
    done
    assert_equals 10 "${weighted_cases}" 'all byte-weighting variants are exercised'
    ((${#mismatches[@]} == 0)) || fail "byte weighting (actual/expected): ${mismatches[*]}"
}

test_monitor_display_fields() {
    local dir="${TEST_ROOT}/display-fields" worker record expected
    local cases=0
    local -A seen_inputs=()
    local speed eta suffix oversized native aria
    native='# Downloading the audio track - 25%'
    aria="${native} (aria2c)"
    mkdir -- "${dir}" || return
    true &
    worker=$!
    wait "${worker}" || return
    printf -v oversized '%080d' 1 || return
    (
        for speed in '     0.00B/s' '1KiB/s' '21.83MiB/s' '0GiB/s' '1.25TiB/s'; do
            printf 'YTDLP_PROGRESS|downloading|25%%|%s|00:00\n%s - %s - 00:00 remaining\n' \
                "${speed}" "${native}" "${speed}" || exit
        done
        for eta in '00:00' '00:59' '99:59:59' '   01:06'; do
            printf 'YTDLP_PROGRESS_V2|m|v|downloading|25|100|0|0|0|25%%|0B/s|%s\n%s - 0B/s - %s remaining\n' \
                "${eta}" "${native}" "${eta}" || exit
        done
        for eta in 0s 3m 1m9s 2h 1h2s 596523h14m7s; do
            printf '[#abc 1B/4B(25%%) DL:2.50MiB ETA:%s]\n%s - 2.50MiB - %s remaining\n' \
                "${eta}" "${aria}" "${eta}" || exit
        done
        # A later size pair cannot override the first GID's explicit percentage.
        printf '[#abc (25%%) DL:2MiB ETA:4s] [#def 3B/4B(75%%) DL:9B]\n%s - 2MiB - 4s remaining\n' "${aria}" || exit
        printf '[#abc 1B/4B(25%%) SPD:0B]\n%s - 0B\n' "${aria}" || exit
        for suffix in 'SYNTH_PRIVATE' 'https://example.invalid/private' 'arbitrary text' \
            $'\t' $'\033[31m' "${oversized}" ']private' ' private'; do
            printf 'YTDLP_PROGRESS|downloading|25%%|2MiB/s%s|00:00\n%s - 00:00 remaining\n' "${suffix}" "${native}" || exit
            printf 'YTDLP_PROGRESS_V2|m|v|downloading|25|100|0|0|0|25%%|2MiB/s|00:00%s\n%s - 2MiB/s\n' "${suffix}" "${native}" || exit
            printf '[#abc 1B/4B(25%%) DL:2MiB%s ETA:4s]\n%s - 4s remaining\n' "${suffix}" "${aria}" || exit
            printf '[#abc 1B/4B(25%%) SPD:2Mi ETA:4s%s]\n%s - 2Mi\n' "${suffix}" "${aria}" || exit
        done
        printf 'YTDLP_PROGRESS|downloading|25%%| Unknown B/s|--:--:--\n%s\n' "${native}" || exit
        printf 'YTDLP_PROGRESS|downloading|25%%||\n%s\n' "${native}" || exit
        printf 'YTDLP_PROGRESS|downloading|25%%|12345B/s|12:60\n%s\n' "${native}" || exit
        printf '[#abc 1B/4B(25%%) DL:1MiB|private ETA:60m60s]\n%s\n' "${aria}" || exit
    ) >"${dir}/matrix" || return
    while IFS= read -r record || [[ -n ${record} ]]; do
        IFS= read -r expected || fail 'unpaired display-field case'
        # Prefix the full input so an empty record also has a valid array key.
        [[ -z ${seen_inputs["x${record}"]+x} ]] || fail 'duplicate display-field input record'
        seen_inputs["x${record}"]=1
        cases=$((cases + 1))
        printf '%s\n' "${record}" >"${dir}/log" || return
        timeout 4s bash "${MONITOR}" "${dir}/log" "${worker}" "${dir}/result" audio "${dir}" \
            >"${dir}/out" 2>"${dir}/err" || return
        printf '26\n%s\n26\n# Download ended before the final file was confirmed.\n' \
            "${expected}" >"${dir}/expected" || return
        cmp -- "${dir}/expected" "${dir}/out" || fail 'unexpected public progress fields'
        [[ ! -s ${dir}/err ]] || fail 'a rejected progress field generated a diagnostic'
    done <"${dir}/matrix"
    assert_equals 53 "${cases}" 'all display-field input/output pairs are exercised'
}

test_monitor_failure_and_input_hardening() {
    local hostile_id hostile_marker

    # Negative control: download and post-processing failures never emit completion.
    start_scenario download-error video
    printf '%s\n' \
        'YTDLP_PLAN|media|18|18|' \
        'YTDLP_PROGRESS_V2|media|18|downloading|500|1000|0|0|0|50.0%|1MiB/s|00:05' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading the media - 50%' 'download error setup'
    finish_failure

    start_scenario postprocess-error video
    printf '%s\n' \
        'YTDLP_PLAN|media|18|18|' \
        'YTDLP_POSTPROCESS|started|FFmpegVideoRemuxer' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Remuxing the media into an MKV container...' \
        'post-process error setup'
    finish_failure

    # Untrusted yt-dlp identifiers must never become Bash syntax or array
    # subscripts. Invalid identifiers fall back to an internal opaque item key.
    start_scenario hostile-format-identifier audio
    hostile_marker="${TEST_ROOT}/hostile-format-id-executed"
    # shellcheck disable=SC2016
    # This command substitution is deliberately kept literal as an attack payload.
    hostile_id='$(touch$IFS'"${hostile_marker}"')'
    printf '%s\n' \
        "YTDLP_PLAN|media|${hostile_id}|${hostile_id}|" \
        "YTDLP_PROGRESS_V2|media|${hostile_id}|downloading|250|1000|0|0|0|25.0%|500KiB/s|00:06" \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading the audio track - 25%' \
        'hostile format identifier uses an internal progress key'
    [[ ! -e ${hostile_marker} ]] \
        || fail 'A hostile format identifier was evaluated as shell syntax.'
    finish_success '/tmp/hostile-format-id.webm'

    # Negative control: extra protocol delimiters are rejected instead of shifting fields.
    start_scenario malformed-delimited-record audio
    printf '%s\n' \
        'YTDLP_PROGRESS_V2|media|bad|identifier|downloading|250|1000|0|0|0|25.0%|500KiB/s|00:06' \
        'YTDLP_PROGRESS_V2|media|251|downloading|500|1000|0|0|0|50.0%|1MiB/s|00:03' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading the audio track - 50%' \
        'malformed delimited progress record is ignored'
    finish_success '/tmp/malformed-delimiter.webm'

    # Negative control: a published path without a target file is not completion.
    start_scenario missing-final-file video
    printf '%s\n' "${SCENARIO_DIR}/missing-output.mkv" >"${RESULT_FILE}"
    finish_failure

    start_scenario fifo-result-record video
    mkfifo -- "${RESULT_FILE}"
    finish_failure

    start_scenario directory-result-record video
    mkdir -- "${RESULT_FILE}"
    finish_failure
}

test_monitor_late_plans() {
    local expected

    start_scenario late-native-plan video
    printf '%s\n' \
        'YTDLP_PROGRESS_V2|m|unrelated|downloading|0|0|0|0|0|2%||' \
        'YTDLP_PROGRESS_V2|m|a|downloading|10|20|0|0|0|50%||' \
        'YTDLP_PLAN|m|v+a|v|a' \
        'YTDLP_PROGRESS_V2|m|unrelated|finished|1000|1000|0|0|0|100%||' \
        'YTDLP_PROGRESS_V2|m|v|downloading|75|80|0|0|0|93%||' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 1/2 - 93%' 'late V1 video position'
    expected=$(map_download_to_zenity 85)
    assert_file_has_line "${CAPTURE_FILE}" "${expected}" \
        'late V1 retains audio bytes under its second slot'
    printf '%s\n' \
        'YTDLP_PLAN|m|v+a|v|a' \
        'YTDLP_PLAN|m|a+v|a|v' \
        'YTDLP_PROGRESS_V2|m|a|finished|20|20|0|0|0|100%||' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/2 - 100%' 'stable audio membership'
    assert_file_not_contains "${CAPTURE_FILE}" 'item 3/2' 'late V1 has no phantom slots'
    finish_success 'late-native.mkv'

    start_scenario late-exact-plan video
    printf '%s\n' \
        'YTDLP_PROGRESS_V2|m|音声|downloading|0|0|0|0|0|10%||' \
        'YTDLP_PLAN_V2|3|video|video|音声' \
        'YTDLP_PLAN_V2|3|video|français|音声' \
        'YTDLP_PROGRESS_V2|m|音声|finished|0|0|0|0|0|100%||' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 3/3 - 100%' 'late Unicode member'
    printf '%s\n' \
        'YTDLP_PLAN_V2|2|音声|video' \
        'YTDLP_PROGRESS_V2|m|unselected|finished|1000|1000|0|0|0|100%||' \
        'YTDLP_PROGRESS_V2|m|français|downloading|0|0|0|0|0|80%||' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/3 - 80%' 'exact plan survives contradictions'
    expected=$(map_download_to_zenity 60)
    assert_file_has_line "${CAPTURE_FILE}" "${expected}" \
        'strict late plan retains observed percentages and excludes foreign progress'
    finish_failure

    start_scenario late-mixed-plan video
    printf '%s\n' \
        '[#abc 1B/4B(25%) DL:1B ETA:1s]' \
        'YTDLP_PROGRESS_V2|m|v|finished|0|0|0|0|0|100%||' \
        'YTDLP_PLAN|m|v+a|v|a' \
        '[#abc 2B/4B(50%) DL:1B ETA:1s]' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/2 - 50% (aria2c)' \
        'named video takes priority over earlier anonymous audio GID'
    expected=$(map_download_to_zenity 90)
    assert_file_has_line "${CAPTURE_FILE}" "${expected}" \
        'late plan keeps video completion in the 80/20 fallback'
    printf '%s\n' 'ARIA2_PLAN|3' '[#abc 3B/4B(75%) DL:1B ETA:1s]' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/2 - 75% (aria2c)' 'same GID keeps its slot'
    finish_failure

    start_scenario late-count-plan audio
    printf '%s\n' \
        '[#abc 1B/4B(25%)]' '[#def 2B/4B(50%)]' \
        'ARIA2_PLAN|2' '[#abc 3B/4B(75%)]' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 1/2 - 75% (aria2c)' 'late count uses arrival order'
    printf '%s\n' '[#fff 4B/4B(100%)]' '[#def 3B/4B(75%)]' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/2 - 75% (aria2c)' 'second GID survives surplus transfer'
    assert_file_not_contains "${CAPTURE_FILE}" 'item 3/2' 'count plan refuses surplus GIDs'
    finish_failure
}

assert_monitor_plan() {
    local worker=$1 label=$2 percent=$3 caption=$4
    local dir="${TEST_ROOT}/plan-limits" bar expected
    shift 4

    printf '%s\n' "$@" >"${dir}/log"
    timeout 4s bash "${MONITOR}" "${dir}/log" "${worker}" "${dir}/absent" video "${dir}" \
        >"${dir}/out" 2>"${dir}/err"
    bar=$(map_download_to_zenity "${percent}")
    printf -v expected '%s\n# Downloading %s\n%s\n# Download ended before the final file was confirmed.' \
        "${bar}" "${caption}" "${bar}"
    assert_file_text_lf "${dir}/out" "${expected}" \
        "${label}: expected ${caption} with bar ${bar}" "${label}: cannot compare monitor output"
    [[ ! -s ${dir}/err ]] || fail "${label}: unexpected progress diagnostic"
}

test_monitor_plan_limits() {
    local worker plan
    local ids='a|b|c|d|e|f|g|h|i|j|k|l|m|n|o|p'
    local overflow="YTDLP_PLAN_V2|17|${ids}|q"
    local finished='YTDLP_PROGRESS_V2|m|q|finished|0|0|0|0|0|100%||'
    local aria='[#a 1B/1B(100%)]'

    # Each fresh monitor drains one log after the worker exits. A previous
    # exact plan could otherwise hide acceptance of a seventeenth format.
    mkdir -- "${TEST_ROOT}/plan-limits"
    true &
    worker=$!
    wait "${worker}"
    assert_monitor_plan "${worker}" v2-one 50 'the media - 50%' \
        'YTDLP_PLAN_V2|1|a' "${finished}" 'YTDLP_PROGRESS_V2|m|a|downloading|0|0|0|0|0|50%||'
    assert_monitor_plan "${worker}" v2-sixteen 6 'item 16/16 - 100%' \
        "YTDLP_PLAN_V2|16|${ids}" 'YTDLP_PROGRESS_V2|m|p|finished|0|0|0|0|0|100%||'
    assert_monitor_plan "${worker}" v2-seventeen 100 'the media - 100%' "${overflow}" "${finished}"
    for plan in '0' '0|a' '01|a' '2|a' '1|a|b' '2|a|a'; do
        assert_monitor_plan "${worker}" "v2-invalid-${plan}" 100 'the media - 100%' \
            "YTDLP_PLAN_V2|${plan}" "${finished}"
    done
    assert_monitor_plan "${worker}" v2-retained 50 'item 2/2 - 100%' \
        'YTDLP_PLAN_V2|2|a|q' "${overflow}" "${finished}"

    # Repeated legacy IDs fill both slots, then fall back to the first completed one.
    assert_monitor_plan "${worker}" native-repeated 100 'item 1/2 - 100%' \
        'YTDLP_PLAN|m|q+q|q|q' "${finished}" "${finished}00:00" "${finished}"

    # Without a valid aria2 plan the video profile reserves two slots.
    assert_monitor_plan "${worker}" aria-one 100 'the media - 100% (aria2c)' 'ARIA2_PLAN|1' "${aria}"
    assert_monitor_plan "${worker}" aria-sixteen 6 'item 1/16 - 100% (aria2c)' 'ARIA2_PLAN|16' "${aria}"
    for plan in '17' '0' '01' '1|extra'; do
        assert_monitor_plan "${worker}" "aria-invalid-${plan}" 50 'item 1/2 - 100% (aria2c)' \
            "ARIA2_PLAN|${plan}" "${aria}"
    done
    assert_monitor_plan "${worker}" aria-retained 6 'item 1/16 - 100% (aria2c)' \
        'ARIA2_PLAN|16' 'ARIA2_PLAN|17' "${aria}"

    # A legacy percentage changes the caption but supplies no missing bytes.
    assert_monitor_plan "${worker}" legacy-no-bytes 10 'the media - 100%' \
        'ARIA2_PLAN|1' '[#a 10B/100B(10%)]' 'YTDLP_PROGRESS|finished|100%||'
}

test_monitor_multistream_unicode_plan() {
    local completed_video_expected maximum_percent complete_expected
    local dir="${TEST_ROOT}/literal-ids" worker option variant item comparison checks=0
    local -a mismatches=()
    completed_video_expected=$(map_download_to_zenity 25)

    # A stopped worker gives one final tick. A single half-complete slot out
    # of two is 25% of the download phase, never half of an unplanned stream.
    mkdir -- "${dir}"
    true &
    worker=$!
    wait "${worker}"
    for option in +O -O; do
        for variant in unknown distinct units; do
            item=1
            case ${variant} in
                unknown)
                    printf '%s\n' 'YTDLP_PLAN_V2|2|v|VO' \
                        'YTDLP_PROGRESS_V2|m|vo|finished|0|0|0|0|0|100%||' \
                        'YTDLP_PROGRESS_V2|m|v|downloading|0|0|0|0|0|50%||' >"${dir}/log"
                    ;;
                distinct)
                    item=2
                    printf '%s\n' 'YTDLP_PLAN_V2|2|V|v' \
                        'YTDLP_PROGRESS_V2|m|v|downloading|0|0|0|0|0|50%||' >"${dir}/log"
                    ;;
                units)
                    printf '%s\n' 'YTDLP_PLAN_V2|2|v|a' \
                        'YTDLP_PROGRESS_V2|m|v|downloading|0|0|0|0|0|50%|2mib/s|' >"${dir}/log"
                    ;;
                *) test_error 'Unknown literal progress variant.' ;;
            esac
            timeout 4s bash "${option}" nocasematch "${MONITOR}" \
                "${dir}/log" "${worker}" "${dir}/absent" video "${dir}" >"${dir}/out" 2>"${dir}/err"
            printf '%s\n# Downloading item %s/2 - 50%%\n%s\n# Download ended before the final file was confirmed.\n' \
                "${completed_video_expected}" "${item}" "${completed_video_expected}" >"${dir}/expected"
            comparison=0
            cmp -- "${dir}/expected" "${dir}/out" || comparison=$?
            ((comparison <= 1)) || test_error 'Cannot compare literal progress records.'
            if ((comparison == 1)) || [[ -s ${dir}/err ]]; then
                mismatches+=("${variant}:${option}")
            fi
            ((checks += 1))
        done
    done
    assert_equals 6 "${checks}" 'all literal progress variants run with both option states'
    ((${#mismatches[@]} == 0)) || fail "case-sensitive progress records: ${mismatches[*]}"

    start_scenario arte-four-streams-unicode video
    printf '%s\n' 'YTDLP_PREPARE|subtitles' >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Preparing and verifying the selected subtitles...' \
        'subtitle preparation stays before the media transfer phase'
    maximum_percent=$(max_percentage "${CAPTURE_FILE}")
    ((maximum_percent < DOWNLOAD_START_VALUE)) \
        || fail 'subtitle preparation incorrectly advanced the transfer or postprocessing phase'
    printf '%s\n' \
        'YTDLP_PLAN_V2|4|vidéo-1080|VF-STF-audio_0-japonais__VO_|français|allemand' \
        'YTDLP_PROGRESS_V2|ring|fr-subtitles|finished|100|100|0|0|0|100.0%||' \
        'YTDLP_PROGRESS_V2|ring|unknown|finished|100|100|0|0|0|100.0%||' \
        'YTDLP_PROGRESS_V2|ring|vidéo-1080+français|finished|100|100|0|0|0|100.0%||' \
        'YTDLP_PROGRESS_V2|ring|vidéo-1080|finished|0|0|0|0|0|100.0%||' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 1/4 - 100%' \
        'four-stream plan reserves every component before progress'
    maximum_percent=$(max_percentage "${CAPTURE_FILE}")
    assert_equals "${completed_video_expected}" "${maximum_percent}" \
        'subtitle and combined hooks do not fill slots; one completed component accounts for one quarter'
    printf '%s\n' \
        'YTDLP_PROGRESS_V2|ring|français|finished|0|0|0|0|0|100.0%||' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 3/4 - 100%' \
        'Unicode ID maps to its exact slot despite out-of-order progress'
    printf '%s\n' \
        'YTDLP_PLAN_V2|4|vidéo-1080|VF-STF-audio_0-japonais__VO_|français|allemand' \
        'YTDLP_PROGRESS_V2|ring|VF-STF-audio_0-japonais__VO_|finished|0|0|0|0|0|100.0%||' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 2/4 - 100%' \
        'repeated plan preserves completed slots and Japanese literal ID'
    printf '%s\n' \
        'YTDLP_PROGRESS_V2|ring|allemand|finished|0|0|0|0|0|100.0%||' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading item 4/4 - 100%' \
        'the fourth component is tracked'
    complete_expected=$(map_download_to_zenity 100)
    maximum_percent=$(max_percentage "${CAPTURE_FILE}")
    assert_equals "${complete_expected}" "${maximum_percent}" \
        'all components finish only the download phase'
    assert_file_has_no_line "${CAPTURE_FILE}" '100' \
        'a completed four-stream transfer is not publication'
    assert_percentages_never_decrease "${CAPTURE_FILE}" 'four-stream Unicode plan'
    printf '%s\n' '[#a 1B/1B(100%)]' >>"${LOG_FILE}"
    finish_success '/tmp/arte-four-streams-unicode.mkv'
    assert_file_has_line "${CAPTURE_FILE}" '# Downloading item 1/4 - 100% (aria2c)' \
        'a new GID falls back to the first free completed item'

    start_scenario arte-invalid-multistream-plan video
    printf '%s\n' \
        'YTDLP_PLAN_V2|4|video|audio' \
        'YTDLP_PLAN_V2|2|same|same' \
        'YTDLP_PLAN_V2|17|a' \
        'YTDLP_PLAN_V2|01|a' \
        'YTDLP_PLAN_V2|2|video|unsafe/name' \
        'YTDLP_PLAN_V2|2|video|audio|surplus' \
        'YTDLP_PROGRESS_V2|ring|one|downloading|10|100|0|0|0|10.0%||' \
        >>"${LOG_FILE}"
    wait_for_text "${CAPTURE_FILE}" 'Downloading the media - 10%' \
        'invalid counts and identifiers leave no partial planned state'
    finish_success '/tmp/arte-invalid-multistream-plan.mkv'
}

main() {
    trap 'cleanup_progress_test "$?"' EXIT

    test_progress_count_read_failure
    test_terminal_progress_observation
    test_monitor_reader_lifecycle
    test_monitor_planning_progress
    test_monitor_direct_transfer_progress
    test_monitor_native_transfer_progress
    test_monitor_video_audio_weighting
    test_monitor_composite_and_postprocess_progress
    test_monitor_failure_and_input_hardening
    test_monitor_display_fields
    test_monitor_byte_estimates
    test_monitor_plan_limits
    test_monitor_multistream_unicode_plan
    test_monitor_late_plans
    printf '%s\n' 'Progress-monitor integration tests passed.'
}

main "$@"
