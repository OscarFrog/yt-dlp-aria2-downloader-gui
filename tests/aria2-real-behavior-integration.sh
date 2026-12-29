#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# ==============================================================================
# Project     : yt-dlp-aria2-downloader-gui
# File        : tests/aria2-real-behavior-integration.sh
# Purpose     : Exercise real aria2 direct-transfer, quiescence and resume behavior.
# ==============================================================================

set -Eeuo pipefail
umask 077

PROJECT_DIR=${PROJECT_DIR:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)}
readonly PROJECT_DIR
BASIC_RUNS=${ARIA2_BEHAVIOR_BASIC_RUNS:-3}
CANCEL_RESTART_RUNS=${ARIA2_BEHAVIOR_CANCEL_RESTART_RUNS:-10}
QUIESCENCE_RUNS=${ARIA2_BEHAVIOR_QUIESCENCE_RUNS:-10}
WAIT_SECONDS=${ARIA2_BEHAVIOR_WAIT_SECONDS:-15}
readonly MIN_COMPLETED_RANGE_BYTES=262144

normalize_bounded_uint() {
    local name=$1
    local raw=$2
    local minimum=$3
    local maximum=$4
    local output_name=$5
    local normalized=0

    [[ ${raw} =~ ^[0123456789]{1,6}$ ]] || {
        (printf 'Error: %s must be a decimal integer between %d and %d.\n' \
            "${name}" "${minimum}" "${maximum}" >&2) || :
        exit 64
    }
    normalized=$((10#${raw}))
    ((normalized >= minimum && normalized <= maximum)) || {
        (printf 'Error: %s must be between %d and %d; found %s.\n' \
            "${name}" "${minimum}" "${maximum}" "${raw}" >&2) || :
        exit 64
    }
    printf -v "${output_name}" '%d' "${normalized}"
}

# Validate tunables before checking dependencies so malformed configuration
# fails deterministically even on a partially provisioned host.
normalize_bounded_uint ARIA2_BEHAVIOR_BASIC_RUNS \
    "${BASIC_RUNS}" 1 1000 BASIC_RUNS
normalize_bounded_uint ARIA2_BEHAVIOR_CANCEL_RESTART_RUNS \
    "${CANCEL_RESTART_RUNS}" 1 1000 CANCEL_RESTART_RUNS
normalize_bounded_uint ARIA2_BEHAVIOR_QUIESCENCE_RUNS \
    "${QUIESCENCE_RUNS}" 1 1000 QUIESCENCE_RUNS
normalize_bounded_uint ARIA2_BEHAVIOR_WAIT_SECONDS \
    "${WAIT_SECONDS}" 1 120 WAIT_SECONDS
readonly BASIC_RUNS CANCEL_RESTART_RUNS QUIESCENCE_RUNS WAIT_SECONDS

for command_name in aria2c awk bash cmp ffmpeg ffprobe find grep mktemp python3 realpath sed sleep stat tail wc; do
    command -v "${command_name}" >/dev/null 2>&1 || {
        (printf 'Error: required command is absent: %s\n' "${command_name}" >&2) || :
        exit 77
    }
done
command -v yt-dlp >/dev/null 2>&1 || {
    (printf 'Error: required command is absent: yt-dlp\n' >&2) || :
    exit 77
}

TEST_ROOT=$(mktemp -d)
readonly TEST_ROOT
SERVER_PID=''
REAL_ARIA2=$(command -v aria2c)
readonly REAL_ARIA2
MEDIA_SIZE=0
SERVER_LOG=''
SERVER_STATE=''
PORT=''
ARIA2_INVOCATION_LOG=''
RUN_FINAL_FILE=''
RUN_DIRECTORY_ID=''
RUN_STATUS=0

cleanup() {
    trap - EXIT HUP INT TERM
    if [[ -n ${SERVER_PID} ]]; then
        kill -TERM -- "${SERVER_PID}" 2>/dev/null || true
        wait "${SERVER_PID}" 2>/dev/null || true
    fi
    rm -rf -- "${TEST_ROOT}" || true
}

trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

assert_av_media() {
    local media_path=$1
    local video_index=''
    local audio_index=''
    local attached_pic=''

    video_index=$(
        ffprobe -v error -select_streams V:0 \
            -show_entries stream=index -of csv=p=0 "${media_path}"
    ) || {
        printf 'FAIL: ffprobe could not inspect content video: %s\n' \
            "${media_path}" >&2
        return 65
    }
    [[ ${video_index} =~ ^[0-9]+$ ]] || {
        printf 'FAIL: media has no content video stream: %s\n' \
            "${media_path}" >&2
        return 65
    }

    attached_pic=$(
        ffprobe -v error -select_streams V:0 \
            -show_entries stream_disposition=attached_pic \
            -of default=noprint_wrappers=1:nokey=1 "${media_path}"
    ) || {
        printf 'FAIL: ffprobe could not inspect content-video disposition: %s\n' \
            "${media_path}" >&2
        return 65
    }
    [[ ${attached_pic} == 0 ]] || {
        printf 'FAIL: selected content video is unexpectedly attached_pic=%s: %s\n' \
            "${attached_pic:-missing}" "${media_path}" >&2
        return 65
    }

    audio_index=$(
        ffprobe -v error -select_streams a:0 \
            -show_entries stream=index -of csv=p=0 "${media_path}"
    ) || {
        printf 'FAIL: ffprobe could not inspect audio: %s\n' \
            "${media_path}" >&2
        return 65
    }
    [[ ${audio_index} =~ ^[0-9]+$ ]] || {
        printf 'FAIL: media has no audio stream: %s\n' \
            "${media_path}" >&2
        return 65
    }
}

# Record the new directory before launch. Comparing two paths resolved
# after a replacement would silently admit the same substitute twice.
check_behavior_directory() {
    local directory=$1 phase=$2 identity
    if ! identity=$(LC_ALL=C stat -c '%d:%i' -- "${directory}") \
        || [[ ! ${identity} =~ ^[0123456789]+:[0123456789]+$ ]]; then
        (printf 'FAIL: unable to inspect scenario directory identity.\n' >&2) || :
        return 70
    fi
    if [[ -d ${directory} && ! -L ${directory} ]]; then
        case ${phase} in
            record)
                RUN_DIRECTORY_ID=${identity}
                return 0
                ;;
            verify)
                if [[ ${identity} == "${RUN_DIRECTORY_ID}" ]]; then return 0; fi
                ;;
            *) return 64 ;;
        esac
    fi
    (printf 'FAIL: scenario directory was replaced or is not a directory.\n' >&2) || :
    return 65
}

# Accept the single LF-terminated record produced by the engine. A path
# from another scenario or a second record is not proof of this transfer.
read_behavior_result() {
    local scenario_dir=$1 result_file=$2
    local expected_dir='' compare_status=0
    RUN_FINAL_FILE=''
    if [[ ! -f ${result_file} || -L ${result_file} || ! -s ${result_file} ]] \
        || ! IFS= read -r RUN_FINAL_FILE <"${result_file}" \
        || [[ -z ${RUN_FINAL_FILE} ]]; then
        (printf 'FAIL: expected one complete result path.\n' >&2) || :
        return 65
    fi
    printf '%s\n' "${RUN_FINAL_FILE}" | cmp -s -- - "${result_file}" || compare_status=$?
    if ((compare_status != 0)); then
        (printf 'FAIL: result record comparison failed (status %d).\n' "${compare_status}" >&2) || :
        ((compare_status == 1)) || return 70
        return 65
    fi
    check_behavior_directory "${scenario_dir}" verify
    expected_dir=$(realpath -e -- "${scenario_dir}") || return 70
    [[ ${RUN_FINAL_FILE%/*} == "${expected_dir}" &&
        -f ${RUN_FINAL_FILE} && ! -L ${RUN_FINAL_FILE} && -s ${RUN_FINAL_FILE} ]] || {
        (printf 'FAIL: result is not regular media in the selected destination.\n' >&2) || :
        return 65
    }
}

# Keep the reader status separate from arithmetic and consume only decimal
# counts emitted by wc. The server appends one line per observation.
server_log_cursor() {
    local count
    if ! count=$(LC_ALL=C wc -l <"${SERVER_LOG}") \
        || [[ ! ${count} =~ ^[0123456789]{1,18}$ ]]; then
        (printf 'FAIL: cannot obtain the server log position.\n' >&2) || :
        return 70
    fi
    printf '%d\n' "$((10#${count} + 1))"
}

run_engine() {
    local scenario=$1
    local url=$2
    local scenario_dir="${TEST_ROOT}/output/${scenario}"
    local result_file="${TEST_ROOT}/${scenario}.result"
    local stdout_file="${TEST_ROOT}/${scenario}.stdout"

    RUN_FINAL_FILE=''
    RUN_STATUS=0
    rm -rf -- "${scenario_dir}"
    mkdir -p -- "${scenario_dir}"
    check_behavior_directory "${scenario_dir}" record
    rm -f -- "${result_file}" "${stdout_file}"
    set +e
    bash "${PROJECT_DIR}/src/download-video.sh" \
        --mode video \
        --output-dir "${scenario_dir}" \
        --result-file "${result_file}" \
        "${url}" >"${stdout_file}" 2>&1
    RUN_STATUS=$?
    set -e
    if ((RUN_STATUS == 0)); then
        read_behavior_result "${scenario_dir}" "${result_file}"
    fi
}

require_aria2_invocation_log() {
    [[ -f ${ARIA2_INVOCATION_LOG} && ! -L ${ARIA2_INVOCATION_LOG} && -r ${ARIA2_INVOCATION_LOG} ]] || {
        printf 'FAIL: the aria2 invocation log is missing or unreadable.\n' >&2
        return 70
    }
}

assert_aria2_used() {
    # The helper returns its admission status explicitly.
    # shellcheck disable=SC2310
    require_aria2_invocation_log || return
    [[ -s ${ARIA2_INVOCATION_LOG} ]] || {
        printf 'FAIL: scenario did not cross the real aria2c boundary.\n' >&2
        return 65
    }
}

assert_aria2_not_used() {
    # The helper returns its admission status explicitly.
    # shellcheck disable=SC2310
    require_aria2_invocation_log || return
    [[ ! -s ${ARIA2_INVOCATION_LOG} ]] || {
        printf 'FAIL: native-fallback scenario unexpectedly crossed the real aria2c boundary.\n' >&2
        return 65
    }
}

assert_private_aria2_invocation() {
    local reader_status=0
    # The helper returns its admission status explicitly.
    # shellcheck disable=SC2310
    require_aria2_invocation_log || return
    python3 -I - "${ARIA2_INVOCATION_LOG}" <<'PY_ARIA2_INVOCATIONS' || reader_status=$?
import sys

seen = exposed = incomplete = False
missing = set()
options = ("--input-file", "--dir", "--load-cookies")
try:
    with open(sys.argv[1], "rb") as log:
        while record := log.readline(6):
            if len(record) != 5 or record[-1:] != b"\n" or any(c not in b"01" for c in record[:4]):
                incomplete = True
                # Resume at a record boundary after an oversized or torn line.
                while record and not record.endswith(b"\n"):
                    record = log.readline(6)
                continue
            seen = True
            missing.update(option for bit, option in zip(record[:3], options, strict=True) if bit == ord("0"))
            exposed |= record[3:4] == b"1"
except OSError:
    incomplete = True
if incomplete:
    print("FAIL: unable to read complete aria2 invocation records.", file=sys.stderr)
if exposed:
    print("FAIL: an HTTP(S) URL leaked into the real aria2c argv.", file=sys.stderr)
    raise SystemExit(65)
if incomplete:
    raise SystemExit(70)
if not seen:
    print("FAIL: scenario did not cross the real aria2c boundary.", file=sys.stderr)
    raise SystemExit(65)
for option in sorted(missing):
    print(f"FAIL: real aria2c invocation did not use {option}.", file=sys.stderr)
if missing:
    raise SystemExit(65)
PY_ARIA2_INVOCATIONS
    case ${reader_status} in
        0 | 65 | 70) return "${reader_status}" ;;
        *)
            printf 'FAIL: aria2 invocation reader exited with status %d.\n' "${reader_status}" >&2
            return 70
            ;;
    esac
}

wait_for_completed_partial_range() {
    local start_line=$1

    # One reader keeps its cursor while the server appends. A torn record
    # cannot release the cancellation barrier.
    python3 -IB - "${SERVER_LOG}" "${start_line}" "${MIN_COMPLETED_RANGE_BYTES}" \
        "${MEDIA_SIZE}" "${WAIT_SECONDS}" <<'PY_PARTIAL_RANGE'
import re
import sys
import time

first, minimum, size, seconds = map(int, sys.argv[2:])
deadline = time.monotonic() + seconds
pending = b""
number = 0
try:
    with open(sys.argv[1], "rb") as log:
        while time.monotonic() < deadline:
            chunk = log.readline(4097)
            if not chunk:
                time.sleep(.05)
                continue
            pending += chunk
            if len(pending) > 4096:
                raise SystemExit(70)
            if not pending.endswith(b"\n"):
                continue
            line, pending = pending, b""
            number += 1
            if number < first or not line.startswith(b"END|/range/media.mp4|"):
                continue
            match = re.fullmatch(rb"END\|/range/media\.mp4\|bytes=([0-9]{1,18})-([0-9]{0,18})\|206\|([0-9]{1,18})\|1\n", line)
            if not match:
                continue
            start = int(match[1])
            end = min(int(match[2]) if match[2] else size - 1, size - 1)
            sent = int(match[3])
            if minimum <= sent < size and sent == end - start + 1:
                raise SystemExit(0)
except OSError:
    raise SystemExit(70)
raise SystemExit(70 if pending else 1)
PY_PARTIAL_RANGE
}

server_is_active() {
    local activity

    # The server atomically publishes one canonical ASCII count with a final LF.
    # Status 1 denotes an observed zero. An unavailable observation is distinct.
    activity=$(
        python3 - "${SERVER_STATE}" <<'PY_ACTIVITY'
import pathlib
import re
import sys

try:
    value = pathlib.Path(sys.argv[1]).read_bytes()
except OSError:
    print("FAIL: unable to read the server activity counter.", file=sys.stderr)
    raise SystemExit(70)
if not re.fullmatch(rb"(?:0|[1-9][0-9]*)\n", value):
    print("FAIL: malformed server activity counter.", file=sys.stderr)
    raise SystemExit(70)
print("idle" if value == b"0\n" else "active")
PY_ACTIVITY
    ) || return 70
    case ${activity} in
        active) return 0 ;;
        idle) return 1 ;;
        *)
            printf 'FAIL: server activity reader returned an unknown state.\n' >&2
            return 70
            ;;
    esac
}

wait_for_server_quiescence() {
    local status
    local deadline=$((SECONDS + WAIT_SECONDS))

    while ((SECONDS < deadline)); do
        # The reader returns explicit statuses for active, idle, and failed observations.
        # shellcheck disable=SC2310
        if server_is_active; then
            # Callers capture this function under set +e. A failed poll
            # must not turn into success on a later idle observation.
            sleep 0.05 || return 70
        else
            status=$?
            ((status == 1)) && return 0
            return "${status}"
        fi
    done
    return 1
}

run_engine_with_monitor() {
    local scenario=$1
    local url=$2
    local cancel_after_partial_range=${3:-false}
    local scenario_dir="${TEST_ROOT}/output/${scenario}"
    local result_file="${TEST_ROOT}/${scenario}.result"
    local log_file="${TEST_ROOT}/${scenario}.engine.log"
    local progress_file="${TEST_ROOT}/${scenario}.progress"
    local engine_pid
    local monitor_pid
    local engine_status=0
    local monitor_status=0
    local server_start_line
    local wait_status=0
    local trace_status=0

    rm -rf -- "${scenario_dir}"
    mkdir -p -- "${scenario_dir}"
    check_behavior_directory "${scenario_dir}" record
    rm -f -- "${result_file}" "${log_file}" "${progress_file}"
    : >"${log_file}"
    if [[ ${cancel_after_partial_range} == true ]]; then
        server_start_line=$(server_log_cursor)
    fi

    bash "${PROJECT_DIR}/src/download-video.sh" \
        --mode video \
        --machine-progress \
        --output-dir "${scenario_dir}" \
        --result-file "${result_file}" \
        "${url}" >"${log_file}" 2>&1 &
    engine_pid=$!

    bash "${PROJECT_DIR}/src/progress-monitor.sh" \
        "${log_file}" "${engine_pid}" "${result_file}" video "${scenario_dir}" \
        >"${progress_file}" &
    monitor_pid=$!

    if [[ ${cancel_after_partial_range} == true ]]; then
        # The children are ours even when the observation or signal fails.
        set +e
        wait_for_completed_partial_range "${server_start_line}"
        wait_status=$?
        set -e
        if ((wait_status != 0)); then
            (printf 'FAIL: partial Range observation failed (status %d).\n' "${wait_status}" >&2) || :
            if ((wait_status == 1)); then wait_status=65; fi
        elif [[ -e ${result_file} || -L ${result_file} ]]; then
            (printf 'FAIL: a result was published before cancellation.\n' >&2) || :
            wait_status=65
        fi
        if ! kill -TERM -- "${engine_pid}" 2>/dev/null; then
            (printf 'FAIL: unable to request cancellation.\n' >&2) || :
            if ((wait_status == 0)); then wait_status=70; fi
        fi
    fi

    wait "${engine_pid}" || engine_status=$?
    wait "${monitor_pid}" || monitor_status=$?
    RUN_STATUS=${engine_status}
    if ((monitor_status != 0)); then
        (printf 'FAIL: progress monitor returned %d for %s.\n' \
            "${monitor_status}" "${scenario}" >&2) || :
        if ((wait_status == 0)); then wait_status=65; fi
    fi

    # Both callers expect an unsuccessful engine run. Its monitor must
    # actually publish progress, without a completion or any result entry.
    python3 -IB - "${progress_file}" "${result_file}" <<'PY_FAILED_PROGRESS' || trace_status=$?
import re
import sys
from pathlib import Path

progress, result = map(Path, sys.argv[1:])
try:
    try:
        result.lstat()
    except FileNotFoundError:
        pass
    else:
        print("FAIL: unexpected result entry after an unsuccessful transfer.", file=sys.stderr)
        raise SystemExit(65)
    if progress.is_symlink() or not progress.is_file():
        raise OSError("missing progress")
    data = progress.read_bytes()
except OSError:
    print("FAIL: unable to inspect progress or result.", file=sys.stderr)
    raise SystemExit(70)
if b'100' in data.split(b'\n'):
    print("FAIL: progress reached 100 without a successful transfer.", file=sys.stderr)
    raise SystemExit(65)
if not re.fullmatch(rb'(?:(?:0|[1-9][0-9]?)\n# [^\0\r\n]+\n)+', data):
    print("FAIL: missing or malformed progress records.", file=sys.stderr)
    raise SystemExit(70)
PY_FAILED_PROGRESS
    ((wait_status == 0)) || return "${wait_status}"
    ((trace_status == 0)) || return "${trace_status}"
    check_behavior_directory "${scenario_dir}" verify
}

prepare_aria2_behavior_fixtures() {
    local server_ready_deadline

    mkdir -p -- \
        "${TEST_ROOT}/web" \
        "${TEST_ROOT}/output" \
        "${TEST_ROOT}/runtime" \
        "${TEST_ROOT}/shim"
    chmod 700 -- "${TEST_ROOT}/runtime"

    # A moderately sized deterministic A/V fixture keeps the resume window observable
    # without making the repeated test expensive.
    ffmpeg -hide_banner -loglevel error -nostdin \
        -f lavfi -i 'testsrc2=size=320x180:rate=24' \
        -f lavfi -i 'sine=frequency=700:sample_rate=48000' \
        -t 30 -shortest \
        -c:v libx264 -preset ultrafast -crf 18 -pix_fmt yuv420p \
        -g 48 -keyint_min 48 -sc_threshold 0 \
        -c:a aac -b:a 128k -movflags +faststart \
        "${TEST_ROOT}/web/media.mp4"
    MEDIA_SIZE=$(stat -c '%s' -- "${TEST_ROOT}/web/media.mp4")
    readonly MEDIA_SIZE
    ((MEDIA_SIZE > 1048576)) || {
        printf 'FAIL: resume fixture is unexpectedly small: %d bytes.\n' "${MEDIA_SIZE}" >&2
        exit 65
    }

    SERVER_LOG="${TEST_ROOT}/server.log"
    readonly SERVER_LOG
    SERVER_STATE="${TEST_ROOT}/server.state"
    readonly SERVER_STATE
    : >"${SERVER_LOG}"

    cat >"${TEST_ROOT}/server.py" <<'PY_SERVER'
from contextlib import contextmanager
import http.server
import os
import pathlib
import re
import socketserver
import sys
import threading
import time
import urllib.parse

root = pathlib.Path(sys.argv[1])
port_file = pathlib.Path(sys.argv[2])
log_file = pathlib.Path(sys.argv[3])
state_file = pathlib.Path(sys.argv[4])
media_path = root / "media.mp4"
media_size = media_path.stat().st_size
log_lock = threading.Lock()
activity_lock = threading.Lock()
active_requests = 0
range_re = re.compile(r"^bytes=(\d+)-(\d*)$")

@contextmanager
def finish_request(phase, publish):
    try:
        yield
    except BaseException as primary:
        try:
            publish()
        except BaseException as secondary:
            try:
                code = secondary.errno if isinstance(secondary, OSError) else None
                code = code if type(code) is int and 0 < code <= 4095 else None
                primary.add_note(f"{phase} also failed (errno={code})")
            except BaseException:
                # A diagnostic failure cannot replace the request failure.
                pass
        raise
    else:
        publish()

def write_log(*fields):
    line = "|".join(str(field).replace("\n", " ") for field in fields) + "\n"
    with log_lock:
        with log_file.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()

def set_activity(delta):
    global active_requests
    with activity_lock:
        next_value = active_requests + delta
        if next_value < 0:
            raise RuntimeError("active request counter became negative")
        active_requests = next_value
        temporary = pathlib.Path(f"{state_file}.tmp")
        temporary.write_text(f"{active_requests}\n", encoding="ascii")
        os.replace(temporary, state_file)

class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, _format, *args):
        return

    def _source_page(self, media_url):
        body = (
            "<!doctype html><html><head><title>aria2 behavior fixture</title>"
            f'<meta property="og:video" content="{media_url}">'
            "</head><body>"
            f'<video controls src="{media_url}"></video>'
            "</body></html>"
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _media_response(self, mode, parsed):
        range_header = self.headers.get("Range", "-")
        start = 0
        end = media_size - 1
        status = 200

        if mode == "error":
            write_log("REQ", parsed.path, range_header, "404")
            self.send_error(404, "deterministic test error")
            return

        if mode == "redirect":
            write_log("REQ", parsed.path, range_header, "302")
            location = "/range/media.mp4?redirected=1"
            self.send_response(302)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return

        if mode == "range" and range_header != "-":
            match = range_re.match(range_header)
            if not match:
                write_log("REQ", parsed.path, range_header, "416")
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{media_size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start = int(match.group(1))
            if start >= media_size:
                write_log("REQ", parsed.path, range_header, "416")
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{media_size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if match.group(2):
                end = min(int(match.group(2)), media_size - 1)
            if end < start:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{media_size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206

        # The no-range endpoint deliberately ignores a Range request and returns
        # the complete object with HTTP 200.
        if mode == "no-range":
            start = 0
            end = media_size - 1
            status = 200

        write_log("REQ", parsed.path, range_header, status)
        self.send_response(status)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Cache-Control", "no-store")
        if mode == "range":
            self.send_header("Accept-Ranges", "bytes")
        else:
            self.send_header("Accept-Ranges", "none")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{media_size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        if self.command == "HEAD":
            write_log("END", parsed.path, range_header, status, 0, 1)
            return

        sent = 0
        complete = 0
        throttle = parsed.query == "resume=1"

        def record_end():
            write_log("END", parsed.path, range_header, status, sent, complete)

        with finish_request("request end record", record_end):
            try:
                with media_path.open("rb") as handle:
                    handle.seek(start)
                    remaining = end - start + 1
                    while remaining:
                        chunk = handle.read(min(32768, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        self.wfile.flush()
                        sent += len(chunk)
                        remaining -= len(chunk)
                        if throttle:
                            # Allow the first range to complete ahead of the other
                            # split connections so cancellation occurs after at
                            # least one persisted aria2 piece, not at an arbitrary
                            # wall-clock instant.
                            time.sleep(0.01 if start == 0 else 0.08)
                complete = int(sent == end - start + 1)
            except (BrokenPipeError, ConnectionResetError):
                complete = 0

    def _dispatch(self):
        set_activity(+1)
        with finish_request("request activity update", lambda: set_activity(-1)):
            self._dispatch_inner()

    def _dispatch_inner(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path.startswith("/source/") and parsed.path.endswith(".html"):
            name = pathlib.PurePosixPath(parsed.path).stem
            mapping = {
                "range": "/range/media.mp4",
                "no-range": "/no-range/media.mp4",
                "redirect": "/redirect/media.mp4",
                "error": "/error/media.mp4",
                "resume": "/range/media.mp4?resume=1",
            }
            media_url = mapping.get(name)
            if media_url is None:
                self.send_error(404)
                return
            self._source_page(media_url)
            return
        if parsed.path == "/range/media.mp4":
            self._media_response("range", parsed)
            return
        if parsed.path == "/no-range/media.mp4":
            self._media_response("no-range", parsed)
            return
        if parsed.path == "/redirect/media.mp4":
            self._media_response("redirect", parsed)
            return
        if parsed.path == "/error/media.mp4":
            self._media_response("error", parsed)
            return
        if parsed.path == "/control/silent-active":
            body = b"ok\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            # Deliberately stay active without touching SERVER_LOG. The former
            # log-size heuristic would falsely declare quiescence in this gap.
            time.sleep(0.50)
            if self.command != "HEAD":
                try:
                    self.wfile.write(body)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
            return
        self.send_error(404)

    def do_GET(self):
        self._dispatch()

    def do_HEAD(self):
        self._dispatch()

class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

with Server(("127.0.0.1", 0), Handler) as server:
    set_activity(0)
    port_file.write_text(str(server.server_address[1]), encoding="ascii")
    server.serve_forever()
PY_SERVER

    python3 "${TEST_ROOT}/server.py" \
        "${TEST_ROOT}/web" "${TEST_ROOT}/port" "${SERVER_LOG}" "${SERVER_STATE}" &
    SERVER_PID=$!
    server_ready_deadline=$((SECONDS + WAIT_SECONDS))
    while ((SECONDS < server_ready_deadline)); do
        [[ -s ${TEST_ROOT}/port && -s ${SERVER_STATE} ]] && break
        kill -0 -- "${SERVER_PID}" 2>/dev/null || {
            printf 'FAIL: local HTTP server exited before publishing readiness.\n' >&2
            exit 65
        }
        sleep 0.05
    done
    [[ -s ${TEST_ROOT}/port && -s ${SERVER_STATE} ]] || {
        printf 'FAIL: local HTTP server did not publish its port/activity state within %ds.\n' \
            "${WAIT_SECONDS}" >&2
        exit 65
    }
    PORT=$(<"${TEST_ROOT}/port")
    readonly PORT

    ARIA2_INVOCATION_LOG="${TEST_ROOT}/aria2-invocations.log"
    readonly ARIA2_INVOCATION_LOG
    export ARIA2_INVOCATION_LOG REAL_ARIA2
    : >"${ARIA2_INVOCATION_LOG}"

    cat >"${TEST_ROOT}/shim/aria2c" <<'EOF_ARIA2_SHIM'
#!/usr/bin/env bash
set -Eeuo pipefail
if (($# == 1)) && [[ $1 == --version || $1 == --help=#all ]]; then
    exec "${REAL_ARIA2:?}" "$@"
fi
# One fixed-size record per transfer. Inspect original arguments here so the
# log contains neither private values nor shell quoting to interpret later.
input_file=0
directory=0
cookies=0
url=0
options=true
for argument in "$@"; do
    case ${argument} in
        *[Hh][Tt][Tt][Pp]://* | *[Hh][Tt][Tt][Pp][Ss]://*) url=1 ;;
    esac
    if [[ ${options} == true ]]; then
        case ${argument} in
            --) options=false ;;
            --input-file=?*) input_file=1 ;;
            --dir=?*) directory=1 ;;
            --load-cookies=?*) cookies=1 ;;
        esac
    fi
done
printf '%d%d%d%d\n' "${input_file}" "${directory}" "${cookies}" "${url}" >>"${ARIA2_INVOCATION_LOG:?}"
exec "${REAL_ARIA2:?}" "$@"
EOF_ARIA2_SHIM
    chmod 700 -- "${TEST_ROOT}/shim/aria2c"
    export PATH="${TEST_ROOT}/shim:${PATH}"
    export XDG_RUNTIME_DIR="${TEST_ROOT}/runtime"
    export YTDLP_ARIA2_SKIP_RUNTIME_UPDATE=1
    YTDLP_ARIA2_YTDLP_BIN=$(command -v yt-dlp)
    export YTDLP_ARIA2_YTDLP_BIN
    export YTDLP_DISABLE_REMOTE_EJS=1
}

test_aria2_server_quiescence() {
    local activity_deadline activity_seen activity_status=1 control_pid
    local control_status iteration log_size_after log_size_before
    local quiescence_status

    # Negative control for quiescence: keep a response active while SERVER_LOG
    # remains byte-for-byte unchanged. The historical log-size stability heuristic
    # would return after roughly 150 ms; explicit activity state must wait for the
    # response to finish.
    for ((iteration = 1; iteration <= QUIESCENCE_RUNS; iteration += 1)); do
        printf '=== server quiescence negative control %d/%d ===\n' \
            "${iteration}" "${QUIESCENCE_RUNS}"
        log_size_before=$(stat -c '%s' -- "${SERVER_LOG}")
        python3 - "${PORT}" <<'PY_QUIESCENCE_CLIENT' >/dev/null 2>&1 &
import sys
import urllib.request

with urllib.request.urlopen(
    f"http://127.0.0.1:{sys.argv[1]}/control/silent-active",
    timeout=5,
) as response:
    response.read()
PY_QUIESCENCE_CLIENT
        control_pid=$!

        activity_seen=false
        activity_deadline=$((SECONDS + WAIT_SECONDS))
        while ((SECONDS < activity_deadline)); do
            set +e
            server_is_active
            activity_status=$?
            set -e
            if ((activity_status == 0)); then
                activity_seen=true
                break
            fi
            if ((activity_status != 1)); then
                break
            fi
            # Route a failed poll through the same client teardown as a
            # failed observation. Status 1 is reserved for observed idle.
            sleep 0.01 || {
                activity_status=70
                break
            }
        done
        if [[ ${activity_seen} != true ]]; then
            (printf 'FAIL: silent-active control never became observable.\n' >&2) || :
            kill -TERM -- "${control_pid}" 2>/dev/null || true
            wait "${control_pid}" 2>/dev/null || true
            ((activity_status == 1)) || exit "${activity_status}"
            exit 65
        fi

        set +e
        wait_for_server_quiescence
        quiescence_status=$?
        set -e
        if ((quiescence_status != 0)); then
            (printf 'FAIL: unable to establish explicit quiescence (status %d).\n' "${quiescence_status}" >&2) || :
            kill -TERM -- "${control_pid}" 2>/dev/null || true
            wait "${control_pid}" 2>/dev/null || true
            ((quiescence_status == 1)) || exit "${quiescence_status}"
            exit 65
        fi
        set +e
        server_is_active
        activity_status=$?
        set -e
        if ((activity_status != 1)); then
            (printf 'FAIL: quiescence did not confirm an idle silent response (status %d).\n' "${activity_status}" >&2) || :
            kill -TERM -- "${control_pid}" 2>/dev/null || true
            wait "${control_pid}" 2>/dev/null || true
            ((activity_status == 0)) || exit "${activity_status}"
            exit 65
        fi

        control_status=0
        wait "${control_pid}" || control_status=$?
        if ((control_status != 0)); then
            printf 'FAIL: silent-active control client returned %d.\n' \
                "${control_status}" >&2
            exit 65
        fi
        log_size_after=$(stat -c '%s' -- "${SERVER_LOG}")
        if [[ ${log_size_after} != "${log_size_before}" ]]; then
            printf 'FAIL: silent-active control unexpectedly changed the server log.\n' >&2
            exit 65
        fi
    done
}

test_aria2_transport_behavior() {
    local iteration start_line

    # Scenario group: Range, no-Range, redirection, and error behavior repeat independently.
    for ((iteration = 1; iteration <= BASIC_RUNS; iteration += 1)); do
        printf '=== aria2 direct behavior iteration %d/%d ===\n' \
            "${iteration}" "${BASIC_RUNS}"

        : >"${ARIA2_INVOCATION_LOG}"
        start_line=$(server_log_cursor)
        run_engine "range-${iteration}" \
            "http://127.0.0.1:${PORT}/range/media.mp4"
        ((RUN_STATUS == 0)) || {
            printf 'FAIL: Range scenario returned %d.\n' "${RUN_STATUS}" >&2
            exit 65
        }
        [[ -f ${RUN_FINAL_FILE} ]] || {
            printf 'FAIL: Range result is absent.\n' >&2
            exit 65
        }
        assert_av_media "${RUN_FINAL_FILE}"
        assert_aria2_used
        assert_private_aria2_invocation
        tail -n +"${start_line}" "${SERVER_LOG}" \
            | awk -F'|' '$1 == "REQ" && $2 == "/range/media.mp4" && $3 ~ /^bytes=/ && $4 == "206" { found=1 } END { exit !found }' || {
            printf 'FAIL: Range endpoint did not observe a Range request.\n' >&2
            exit 65
        }

        : >"${ARIA2_INVOCATION_LOG}"
        start_line=$(server_log_cursor)
        run_engine "no-range-${iteration}" \
            "http://127.0.0.1:${PORT}/no-range/media.mp4"
        ((RUN_STATUS == 0)) || {
            printf 'FAIL: no-Range scenario returned %d.\n' "${RUN_STATUS}" >&2
            exit 65
        }
        [[ -f ${RUN_FINAL_FILE} ]] || {
            printf 'FAIL: no-Range result is absent.\n' >&2
            exit 65
        }
        assert_av_media "${RUN_FINAL_FILE}"
        assert_aria2_used
        assert_private_aria2_invocation
        tail -n +"${start_line}" "${SERVER_LOG}" \
            | awk -F'|' '$1 == "REQ" && $2 == "/no-range/media.mp4" && $4 == 200 { found=1 } END { exit !found }' || {
            printf 'FAIL: no-Range endpoint was not transferred successfully with HTTP 200.\n' >&2
            exit 65
        }

        : >"${ARIA2_INVOCATION_LOG}"
        start_line=$(server_log_cursor)
        run_engine "redirect-${iteration}" \
            "http://127.0.0.1:${PORT}/source/redirect.html"
        ((RUN_STATUS == 0)) || {
            printf 'FAIL: redirect scenario returned %d.\n' "${RUN_STATUS}" >&2
            exit 65
        }
        [[ -f ${RUN_FINAL_FILE} ]] || {
            printf 'FAIL: redirect result is absent.\n' >&2
            exit 65
        }
        assert_av_media "${RUN_FINAL_FILE}"
        # Page-derived Referer is intentionally non-replay-safe.
        assert_aria2_not_used
        tail -n +"${start_line}" "${SERVER_LOG}" \
            | awk -F'|' '
                $1 == "REQ" && $2 == "/redirect/media.mp4" && $4 == 302 { redirect=1 }
                $1 == "REQ" && $2 == "/range/media.mp4" { target=1 }
                END { exit !(redirect && target) }
            ' || {
            printf 'FAIL: controlled redirect was not followed to the Range endpoint.\n' >&2
            exit 65
        }

        : >"${ARIA2_INVOCATION_LOG}"
        start_line=$(server_log_cursor)
        run_engine_with_monitor "error-${iteration}" \
            "http://127.0.0.1:${PORT}/source/error.html" false
        ((RUN_STATUS == 1)) || {
            printf 'FAIL: HTTP error scenario returned %d instead of 1.\n' "${RUN_STATUS}" >&2
            exit 65
        }
        [[ ! -e ${TEST_ROOT}/error-${iteration}.result && ! -L ${TEST_ROOT}/error-${iteration}.result ]] || {
            printf 'FAIL: HTTP error scenario published a result-file.\n' >&2
            exit 65
        }
        # Page-derived Referer is intentionally non-replay-safe.
        assert_aria2_not_used
        tail -n +"${start_line}" "${SERVER_LOG}" \
            | awk -F'|' '$1 == "REQ" && $2 == "/error/media.mp4" && $4 == "404" { found=1 } END { exit !found }' || {
            printf 'FAIL: deterministic HTTP error endpoint was never reached.\n' >&2
            exit 65
        }
    done
}

# Account for the union of flushed byte intervals after the restart marker.
# A retried or overlapping range cannot fill a hole elsewhere in the media.
assert_restart_coverage() {
    local marker=$1
    python3 -IB - "${SERVER_LOG}" "${marker}" "${MEDIA_SIZE}" <<'PY_RESTART'
from collections import Counter
import re
import sys
from typing import NoReturn

def reject(reason: str) -> NoReturn:
    print(f"FAIL: clean restart {reason}.", file=sys.stderr)
    raise SystemExit(65)


marker = sys.argv[2].encode("ascii") + b"\n"
size = int(sys.argv[3])
requests = Counter()
intervals = []
seen = ranged = False
try:
    with open(sys.argv[1], "rb") as log:
        for record in log:
            if record == marker:
                if seen:
                    reject("has a duplicate marker")
                seen = True
                continue
            if not seen:
                continue
            if not record.endswith(b"\n"):
                reject("has a truncated record")
            fields = record[:-1].split(b"|")
            if len(fields) not in (4, 6) or fields[1] != b"/range/media.mp4":
                reject("has an unexpected record")
            kind, _, header, status = fields[:4]
            key = header, status
            if kind == b"REQ" and len(fields) == 4:
                requests[key] += 1
                continue
            if kind != b"END" or len(fields) != 6 or not requests[key]:
                reject("has an unmatched response")
            requests[key] -= 1
            if status == b"200" and header == b"-":
                start, end = 0, size - 1
            elif status == b"206":
                match = re.fullmatch(rb"bytes=([0-9]{1,18})-([0-9]{0,18})", header)
                if not match:
                    reject("has a malformed range")
                start = int(match[1])
                end = min(int(match[2]) if match[2] else size - 1, size - 1)
            else:
                reject("has an invalid response status")
            if not re.fullmatch(rb"[0-9]{1,18}", fields[4]) or fields[5] not in (b"0", b"1"):
                reject("has invalid transfer counts")
            sent = int(fields[4])
            if not (0 <= start <= end < size) or sent > end - start + 1:
                reject("exceeds the declared range")
            if sent == 0:
                continue  # HEAD or a disconnected client proves no payload.
            if (fields[5] == b"1") != (sent == end - start + 1):
                reject("has an inconsistent completion flag")
            # aria2 can split an open-ended response after receiving a prefix.
            # Only bytes actually flushed by the server contribute.
            intervals.append((start, start + sent))
            ranged |= status == b"206"
except OSError:
    print("FAIL: unable to inspect the restart log.", file=sys.stderr)
    raise SystemExit(70)

if not seen or not ranged:
    reject("lacks a fresh Range payload")
covered = 0
for start, stop in sorted(intervals):
    if start > covered:
        reject("left a gap in the served media")
    covered = max(covered, stop)
if covered != size:
    reject("did not serve the whole media")
PY_RESTART
}

test_aria2_cancel_clean_restart() {
    local cancellation_leftovers iteration marker
    local quiescence_status result_file scenario scenario_dir

    # Scenario: cancel after a substantial partial 206 response, prove that the
    # private aria2 state is removed, then prove a clean restart downloads the
    # complete object without reusing stale partial state.
    for ((iteration = 1; iteration <= CANCEL_RESTART_RUNS; iteration += 1)); do
        printf '=== aria2 cancel-clean-restart iteration %d/%d ===\n' \
            "${iteration}" "${CANCEL_RESTART_RUNS}"
        scenario="cancel-restart-${iteration}"
        scenario_dir="${TEST_ROOT}/output/${scenario}"
        result_file="${TEST_ROOT}/${scenario}.result"
        quiescence_status=0

        : >"${ARIA2_INVOCATION_LOG}"
        run_engine_with_monitor "${scenario}" \
            "http://127.0.0.1:${PORT}/range/media.mp4?resume=1" true
        ((RUN_STATUS == 143)) || {
            printf 'FAIL: canceled resume setup returned %d instead of 143.\n' "${RUN_STATUS}" >&2
            exit 65
        }
        [[ ! -e ${result_file} && ! -L ${result_file} ]] || {
            printf 'FAIL: canceled resume setup published a result-file.\n' >&2
            exit 65
        }
        assert_aria2_used
        assert_private_aria2_invocation

        # Wait for in-flight server work to finish before proving the
        # privacy-first cancellation contract. This makes the filesystem
        # assertion causally follow transport quiescence.
        set +e
        wait_for_server_quiescence
        quiescence_status=$?
        set -e
        if ((quiescence_status != 0)); then
            ((quiescence_status == 1)) || exit "${quiescence_status}"
            printf 'FAIL: local server did not quiesce after cancellation within %ds.\n' \
                "${WAIT_SECONDS}" >&2
            exit 65
        fi

        # The private aria2 staging area, partial payload, control file, input
        # file, manifest, and cookie jar must not survive ordinary cancellation.
        check_behavior_directory "${scenario_dir}" verify
        cancellation_leftovers=''
        cancellation_leftovers=$(
            find "${scenario_dir}" -mindepth 1 -maxdepth 1 -print
        ) || {
            printf 'FAIL: unable to inspect cancellation output directory: %s\n' \
                "${scenario_dir}" >&2
            exit 65
        }
        if [[ -n ${cancellation_leftovers} ]]; then
            printf 'FAIL: cancellation left private aria2 staging or partial data in the output directory.\n' >&2
            printf '%s\n' "${cancellation_leftovers}" >&2
            find "${scenario_dir}" -mindepth 1 -maxdepth 2 \
                -printf '%y %m %p\n' >&2 || true
            exit 65
        fi

        check_behavior_directory "${scenario_dir}" verify
        marker="MARK|restart|${iteration}"
        printf '%s\n' "${marker}" >>"${SERVER_LOG}"

        : >"${ARIA2_INVOCATION_LOG}"
        RUN_FINAL_FILE=''
        RUN_STATUS=0
        set +e
        bash "${PROJECT_DIR}/src/download-video.sh" \
            --mode video \
            --output-dir "${scenario_dir}" \
            --result-file "${result_file}" \
            "http://127.0.0.1:${PORT}/range/media.mp4?resume=1" \
            >"${TEST_ROOT}/${scenario}.restart.stdout" 2>&1
        RUN_STATUS=$?
        set -e

        ((RUN_STATUS == 0)) || {
            printf 'FAIL: clean restart after cancellation returned %d.\n' \
                "${RUN_STATUS}" >&2
            exit 65
        }
        read_behavior_result "${scenario_dir}" "${result_file}"
        assert_av_media "${RUN_FINAL_FILE}"
        assert_aria2_used
        assert_private_aria2_invocation

        set +e
        wait_for_server_quiescence
        quiescence_status=$?
        set -e
        if ((quiescence_status != 0)); then
            ((quiescence_status == 1)) || exit "${quiescence_status}"
            printf 'FAIL: local server did not quiesce before restart accounting.\n' >&2
            exit 65
        fi

        assert_restart_coverage "${marker}"
    done
}

main() {
    prepare_aria2_behavior_fixtures
    test_aria2_server_quiescence
    test_aria2_transport_behavior
    test_aria2_cancel_clean_restart
    printf 'Real aria2 Range/no-Range/cancel-clean-restart and native Referer-fallback integration passed.\n'
}

main "$@"
