#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/ffmpeg-real-progress-integration.sh
# Purpose     : Validate real FFmpeg progress parsing and global progress bounds.
# ==============================================================================

set -Eeuo pipefail
umask 077

PROJECT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
readonly PROJECT_DIR
readonly MONITOR="${PROJECT_DIR}/src/progress-monitor.sh"

for command_name in awk ffmpeg ffprobe grep mktemp python3 sleep stat tail; do
    command -v "${command_name}" >/dev/null 2>&1 || {
        (printf 'Error: required command is absent: %s\n' "${command_name}" >&2) || :
        exit 77
    }
done

TEST_ROOT=''
WORKER_PID=''
MONITOR_PID=''
WAIT_SECONDS=${FFMPEG_REAL_PROGRESS_WAIT_SECONDS:-20}
[[ ${WAIT_SECONDS} =~ ^[0123456789]{1,3}$ ]] || {
    (printf 'Error: FFMPEG_REAL_PROGRESS_WAIT_SECONDS must be an integer between 1 and 120.\n' >&2) || :
    exit 64
}
WAIT_SECONDS=$((10#${WAIT_SECONDS}))
((WAIT_SECONDS >= 1 && WAIT_SECONDS <= 120)) || {
    (printf 'Error: FFMPEG_REAL_PROGRESS_WAIT_SECONDS must be between 1 and 120.\n' >&2) || :
    exit 64
}
readonly WAIT_SECONDS

cleanup() {
    trap - EXIT HUP INT TERM
    if [[ -n ${MONITOR_PID} ]]; then
        kill -TERM -- "${MONITOR_PID}" 2>/dev/null || true
        wait "${MONITOR_PID}" 2>/dev/null || true
    fi
    if [[ -n ${WORKER_PID} ]]; then
        kill -TERM -- "${WORKER_PID}" 2>/dev/null || true
        wait "${WORKER_PID}" 2>/dev/null || true
    fi
    if [[ -n ${TEST_ROOT} ]]; then
        rm -rf -- "${TEST_ROOT}" || true
    fi
}

create_real_ffmpeg_fixture() {
    local input=$1

    ffmpeg -hide_banner -loglevel error -nostdin \
        -f lavfi -i 'testsrc2=size=160x90:rate=10' \
        -f lavfi -i 'sine=frequency=1000:sample_rate=44100' \
        -t 0.75 -shortest -c:v libx264 -preset ultrafast -pix_fmt yuv420p \
        -c:a aac "${input}"
}

probe_duration_us() {
    local input=$1
    local duration_us

    duration_us=$(
        LC_ALL=C ffprobe -v error -show_entries format=duration \
            -of default=noprint_wrappers=1:nokey=1 "${input}" \
            | LC_ALL=C awk '
                NR == 1 && /^[0-9]+([.][0-9]+)?$/ { seconds = $0; valid = 1 }
                END { if (NR == 1 && valid) printf "%.0f\n", seconds * 1000000 }
            '
    ) || return
    [[ ${duration_us} =~ ^[1-9][0-9]*$ ]] || {
        (printf 'FAIL: unable to determine real FFmpeg input duration.\n' >&2) || :
        exit 65
    }
    printf '%s\n' "${duration_us}"
}

run_real_ffmpeg_worker() {
    local run=$1
    local input=$2
    local output=$3
    local log_file=$4
    local error_file=$5
    local ready_file=$6
    local allow_file=$7
    local result_file=$8
    local duration_us=$9
    local capture_ref=${10}
    local bounds_file=${11}
    local before after
    local publish_deadline

    printf '%s\n' \
        'YTDLP_PLAN|media|22|22|' \
        'YTDLP_PROGRESS_V2|media|22|finished|1000|1000|0|0|0|100.0%|2MiB/s|00:00' \
        'YTDLP_POSTPROCESS|started|FFmpegVideoRemuxer' \
        "FFMPEG_PROGRESS_DURATION|${duration_us}" >>"${log_file}"

    ffmpeg -hide_banner -loglevel warning -nostdin -nostats \
        -stats_period 0.25 -progress pipe:1 -re -i "${input}" \
        -map 0 -dn -ignore_unknown -c copy -y "${output}" \
        >>"${log_file}" 2>>"${error_file}"

    ffprobe -v error -select_streams v:0 \
        -show_entries stream=index -of csv=p=0 "${output}" \
        | grep -Eq '^[0-9]+$' || {
        (printf 'FAIL: real FFmpeg output has no video stream on run %d.\n' \
            "${run}" >&2) || :
        exit 65
    }
    ffprobe -v error -select_streams a:0 \
        -show_entries stream=index -of csv=p=0 "${output}" \
        | grep -Eq '^[0-9]+$' || {
        (printf 'FAIL: real FFmpeg output has no audio stream on run %d.\n' \
            "${run}" >&2) || :
        exit 65
    }

    : >"${ready_file}"
    publish_deadline=$((SECONDS + WAIT_SECONDS))
    while [[ ! -e ${allow_file} ]] && ((SECONDS < publish_deadline)); do
        sleep 0.05
    done
    [[ -e ${allow_file} ]] || {
        (printf 'FAIL: publication handshake timed out on run %d.\n' \
            "${run}" >&2) || :
        exit 65
    }
    # The parent's descriptor pins the monitor's append-only output. Bytes added
    # between these two samples cannot establish the exact publication order.
    before=$(LC_ALL=C stat -Lc '%d %i %s' -- "${capture_ref}") || {
        (printf 'TEST ERROR: cannot sample progress before result publication on run %d.\n' "${run}" >&2) || :
        return 2
    }
    printf '%s\n' "${output}" >"${result_file}" || return "$?"
    after=$(LC_ALL=C stat -Lc '%d %i %s' -- "${capture_ref}") || {
        (printf 'TEST ERROR: cannot sample progress after result publication on run %d.\n' "${run}" >&2) || :
        return 2
    }
    printf '%s\n%s\n' "${before}" "${after}" >"${bounds_file}" || return "$?"
}

# The private producer emits LF-terminated records. Before publication its last
# record may still be growing, so inspect only the bytes present at this sample.
# Status 75 requests another live sample, 2 reports an observation error, and 65
# reports a violated protocol or test expectation.
observe_real_progress_capture() {
    python3 -I -B - "$@" <<'PY_FFMPEG_OBSERVATION'
from contextlib import contextmanager
import os
import re
import stat
import sys
from typing import Never

if len(sys.argv) < 4:
    raise SystemExit(64)
stage, run, path = sys.argv[1:4]
if (stage not in ('worker', 'prepublication', 'terminal')
        or len(sys.argv) != (5 if stage == 'terminal' else 4)
        or not run.isascii() or not run.isdecimal()):
    raise SystemExit(64)


def refuse(status: int, message: str) -> Never:
    prefix = 'TEST ERROR' if status == 2 else 'FAIL'
    try:
        os.write(2, f'{prefix}: {message} on run {run}.\n'.encode('ascii'))
    except OSError:
        pass
    raise SystemExit(status)


@contextmanager
def regular_file(filename):
    stream = os.fdopen(os.open(filename, os.O_RDONLY | os.O_NONBLOCK), 'rb')
    try:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            refuse(2, 'expected a regular observation file')
        yield stream
    finally:
        primary = sys.exception()
        try:
            stream.close()
        except OSError:
            if primary is None:
                raise


saw_end = saw_time = saw_range = saw_final = False
previous = -1
try:
    with regular_file(path) as capture:
        info = os.fstat(capture.fileno())
        if stage == 'terminal':
            with regular_file(sys.argv[4]) as bounds:
                # Linux device, inode and byte count fit in 20 decimal digits.
                triple = rb'([0-9]{1,20}) ([0-9]{1,20}) ([0-9]{1,20})\n'
                pair = re.fullmatch(triple + triple, bounds.read(127))
            if pair is None:
                refuse(2, 'invalid publication bounds')
            lower_dev, lower_ino, lower, upper_dev, upper_ino, upper = map(int, pair.groups())
            if ((lower_dev, lower_ino) != (info.st_dev, info.st_ino)
                    or (upper_dev, upper_ino) != (info.st_dev, info.st_ino)
                    or not 0 <= lower <= upper <= info.st_size):
                refuse(2, 'publication bounds do not match the capture')
        remaining = info.st_size
        while remaining:
            start = info.st_size - remaining
            record = capture.readline(remaining)
            if not record:
                refuse(2, 'progress file shortened during observation')
            remaining -= len(record)
            if not record.endswith(b'\n'):
                if remaining:
                    refuse(2, 'progress file shortened during observation')
                if stage != 'prepublication':
                    refuse(65, 'incomplete terminal progress record' if stage == 'terminal' else 'incomplete FFmpeg log record')
                break
            line = record[:-1]
            if stage == 'worker':
                saw_end |= line == b'progress=end'
                saw_time |= re.fullmatch(rb'out_time_us=[0-9]+', line) is not None
                continue
            if line.startswith(b'#'):
                positive = line[1:].strip(b' \t') == b'Download complete.'
            else:
                digits = line.lstrip(b'0') or b'0'
                if not line.isdigit() or len(digits) > 3 or int(digits) > 100:
                    refuse(65, 'invalid global progress percentage')
                value = int(digits)
                if value < previous:
                    refuse(65, f'progress decreased from {previous} to {value}')
                previous = value
                saw_range |= 95 <= value <= 98
                saw_final |= line == b'100'
                positive = value == 100
            if positive:
                if stage == 'prepublication' or start + len(record) <= lower:
                    refuse(65, 'completion appeared before result-file publication')
                if start < upper:
                    refuse(2, 'cannot order completion relative to result-file publication')
        if stage != 'prepublication' and os.fstat(capture.fileno()).st_size != info.st_size:
            refuse(2, 'progress file changed during observation')
except OSError:
    refuse(2, 'unable to read progress file')

if stage == 'worker':
    if not saw_end:
        refuse(65, 'FFmpeg never emitted progress=end')
    if not saw_time:
        refuse(65, 'FFmpeg out_time_us was not captured')
elif stage == 'prepublication':
    if not saw_range:
        raise SystemExit(75)
elif not saw_final:
    refuse(65, 'final 100 is absent')
PY_FFMPEG_OBSERVATION
}

# Before release both owned children must remain alive. After release the worker
# finishes first in this wait order. If it failed, leave a still-running monitor
# to cleanup. Two failures observed together have no proven causal order.
collect_progress_children() {
    local phase=$1 run=$2 error_file=$3
    local role pid status observed=0 failures=0 failure_status=65

    for role in worker monitor; do
        if [[ ${role} == worker ]]; then
            pid=${WORKER_PID}
        else
            pid=${MONITOR_PID}
        fi
        if [[ ${phase} == before ]] || ((failures)); then
            if kill -0 "${pid}" 2>/dev/null || [[ -d /proc/${pid} ]]; then
                continue
            fi
        fi

        status=0
        wait "${pid}" || status=$?
        if [[ ${role} == worker ]]; then
            WORKER_PID=''
            if ((status != 0)) && [[ -s ${error_file} ]]; then
                (tail -n 40 -- "${error_file}" >&2) || :
            fi
        else
            MONITOR_PID=''
        fi
        observed=1
        if [[ ${phase} == before ]] || ((status != 0)); then
            (printf 'FAIL: %s exited with status %d (observed %s publication release) on run %d.\n' \
                "${role}" "${status}" "${phase}" "${run}" >&2) || :
        fi
        if ((status != 0)); then
            failures=$((failures + 1))
            failure_status=${status}
        fi
    done
    if ((failures > 1)); then
        (printf 'TEST ERROR: unable to order the two child failures on run %d.\n' "${run}" >&2) || :
        return 2
    fi
    if ((failures)) || { [[ ${phase} == before ]] && ((observed)); }; then
        return "${failure_status}"
    fi
    return 0
}

wait_for_worker_barrier() {
    local run=$1
    local log_file=$2
    local ready_file=$3
    local error_file=$4
    local log_deadline=$((SECONDS + WAIT_SECONDS))

    while [[ ! -e ${ready_file} ]] && ((SECONDS < log_deadline)); do
        # shellcheck disable=SC2310 # The collector explicitly returns its observation or child status.
        collect_progress_children before "${run}" "${error_file}" || return "$?"
        sleep 0.05
    done
    [[ -e ${ready_file} ]] || {
        # shellcheck disable=SC2310 # The collector explicitly returns its observation or child status.
        collect_progress_children before "${run}" "${error_file}" || return "$?"
        (printf 'FAIL: FFmpeg worker never reached publication barrier on run %d.\n' \
            "${run}" >&2) || :
        tail -n 40 -- "${error_file}" >&2 || true
        exit 65
    }
    # The worker creates ready after FFmpeg exits and ffprobe checks both streams.
    observe_real_progress_capture worker "${run}" "${log_file}"
}

wait_for_prepublication_progress() {
    local run=$1
    local capture_file=$2
    local result_file=$3
    local error_file=$4
    local capture_deadline=$((SECONDS + WAIT_SECONDS))
    local status=0

    # shellcheck disable=SC2310 # Status 75 means the monitor has not written the expected range yet.
    until observe_real_progress_capture prepublication "${run}" "${capture_file}"; do
        status=$?
        ((status == 75)) || return "${status}"
        # shellcheck disable=SC2310 # The collector explicitly returns its observation or child status.
        collect_progress_children before "${run}" "${error_file}" || return "$?"
        if ((SECONDS >= capture_deadline)); then
            (printf 'FAIL: monitor did not render FFmpeg progress before publication on run %d.\n' \
                "${run}" >&2) || :
            exit 65
        fi
        sleep 0.05
    done
    [[ ! -e ${result_file} ]] || {
        (printf 'FAIL: worker published result before handshake release on run %d.\n' \
            "${run}" >&2) || :
        exit 65
    }
}

assert_real_progress_history() {
    local run=$1
    local capture_ref=$2
    local bounds_file=$3

    observe_real_progress_capture terminal "${run}" "${capture_ref}" "${bounds_file}"
}

test_real_ffmpeg_progress_run() {
    local run=$1
    local input=$2
    local duration_us=$3
    local run_dir="${TEST_ROOT}/run-${run}"
    local output="${run_dir}/output.mkv"
    local log_file="${run_dir}/download.log"
    local result_file="${run_dir}/result.txt"
    local capture_file="${run_dir}/progress.txt"
    local error_file="${run_dir}/ffmpeg.err"
    local ready_file="${run_dir}/ready-to-publish"
    local allow_file="${run_dir}/allow-publish"
    local bounds_file="${run_dir}/publication-bounds" capture_fd capture_ref history_status=0

    mkdir -p -- "${run_dir}"
    : >"${log_file}"
    : >"${capture_file}"
    exec {capture_fd}>>"${capture_file}"
    capture_ref="/dev/fd/${capture_fd}"

    run_real_ffmpeg_worker \
        "${run}" "${input}" "${output}" "${log_file}" "${error_file}" \
        "${ready_file}" "${allow_file}" "${result_file}" "${duration_us}" "${capture_ref}" "${bounds_file}" &
    WORKER_PID=$!

    bash "${MONITOR}" \
        "${log_file}" "${WORKER_PID}" "${result_file}" video \
        "${run_dir}" >&"${capture_fd}" &
    MONITOR_PID=$!

    wait_for_worker_barrier "${run}" "${log_file}" "${ready_file}" "${error_file}"
    wait_for_prepublication_progress "${run}" "${capture_ref}" "${result_file}" "${error_file}"

    # shellcheck disable=SC2310 # The collector explicitly returns its observation or child status.
    collect_progress_children before "${run}" "${error_file}" || return "$?"
    : >"${allow_file}"
    # shellcheck disable=SC2310 # Keep the child status while closing the capture.
    collect_progress_children after "${run}" "${error_file}" || history_status=$?
    if ((history_status == 0)); then
        if [[ ${capture_file} -ef ${capture_ref} ]]; then
            # shellcheck disable=SC2310 # Close the capture before returning the explicit terminal verdict.
            assert_real_progress_history "${run}" "${capture_ref}" "${bounds_file}" || history_status=$?
        else
            (printf 'TEST ERROR: monitor capture identity changed on run %d.\n' "${run}" >&2) || :
            history_status=2
        fi
    fi
    exec {capture_fd}>&- || {
        (printf 'TEST ERROR: cannot close the progress capture on run %d.\n' "${run}" >&2) || :
        if ((history_status == 0)); then
            history_status=2
        fi
    }
    return "${history_status}"
}

main() {
    local input
    local duration_us
    local run

    trap cleanup EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM

    TEST_ROOT=$(mktemp -d)
    readonly TEST_ROOT
    input="${TEST_ROOT}/input.mp4"

    # The three stability runs consume the same immutable input. Building and
    # probing that fixture once preserves three independent FFmpeg/monitor
    # executions without repeating unrelated setup work.
    create_real_ffmpeg_fixture "${input}"
    duration_us=$(probe_duration_us "${input}")
    for run in 1 2 3; do
        test_real_ffmpeg_progress_run "${run}" "${input}" "${duration_us}"
    done

    printf 'Real FFmpeg progress integration passed (3/3).\n'
}

main "$@"
